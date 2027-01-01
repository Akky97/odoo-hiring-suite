from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

PROGRESS_STATES = [
    ('pending', 'Pending'),
    ('in_progress', 'In Progress'),
    ('cleared', 'Cleared'),
    ('failed', 'Failed'),
    ('skipped', 'Skipped'),
    ('not_applicable', 'Not Applicable'),
]

# What counts as "this candidate is past this stage" when deciding whether a
# later stage may open. Skipping and not-applicable count: both are deliberate
# decisions that the candidate does not owe this step.
CLEARED_STATES = ('cleared', 'skipped', 'not_applicable')
CLOSED_STATES = CLEARED_STATES + ('failed',)


class HrApplicantStageProgress(models.Model):
    """Where one candidate stands at one configured stage.

    Separate from hr.job.selection.stage because the two have different
    lifetimes: a stage is edited and archived by HR, a progress row is written
    once per candidate and must survive that editing intact. Hence
    ondelete='restrict' on the stage — history that silently loses its subject
    is not history.
    """
    _name = 'hr.applicant.stage.progress'
    _description = 'Applicant Stage Progress'
    _order = 'applicant_id, sequence, id'
    _rec_name = 'display_name'

    applicant_id = fields.Many2one(
        'hr.applicant', required=True, ondelete='cascade', index=True)
    selection_stage_id = fields.Many2one(
        'hr.job.selection.stage', string="Stage", required=True, ondelete='restrict', index=True)

    # Snapshotted through related-stored fields so reporting and ordering do not
    # break when HR renames or reorders a stage mid-recruitment.
    stage_type = fields.Selection(related='selection_stage_id.stage_type', store=True, index=True)
    sequence = fields.Integer(related='selection_stage_id.sequence', store=True)
    is_mandatory = fields.Boolean(related='selection_stage_id.is_mandatory', store=True)
    passing_criteria = fields.Selection(related='selection_stage_id.passing_criteria')
    min_passing_score = fields.Float(related='selection_stage_id.min_passing_score')

    job_id = fields.Many2one(related='applicant_id.job_id', store=True, index=True)
    company_id = fields.Many2one(related='applicant_id.company_id', store=True, index=True)
    poc_user_id = fields.Many2one(
        'res.users', string="Responsible",
        help="Defaults to the stage owner, but can be reassigned per candidate.")

    # Not tracked on this model: the audit trail that matters lives on the
    # applicant's chatter, where a recruiter actually reads it, and is written
    # by the override and reopen actions below.
    state = fields.Selection(
        PROGRESS_STATES, required=True, default='pending', index=True)
    score = fields.Float(help="Normalised result, whichever engine produced it.")
    started_on = fields.Datetime(readonly=True, copy=False)
    closed_on = fields.Datetime(readonly=True, copy=False)
    remarks = fields.Text(help="Required when overriding a result.")

    # Audit. Set only on override, never cleared, and tracked on the applicant's
    # chatter so the trail survives even if the row is later edited.
    override_user_id = fields.Many2one('res.users', string="Overridden By", readonly=True, copy=False)
    override_date = fields.Datetime(readonly=True, copy=False)
    is_overridden = fields.Boolean(compute='_compute_is_overridden', store=True)

    _score_positive = models.Constraint(
        'CHECK (score >= 0)',
        "A stage score cannot be negative.",
    )
    _one_row_per_stage = models.Constraint(
        'UNIQUE(applicant_id, selection_stage_id)',
        "This candidate already has a row for that stage.",
    )

    @api.depends('override_user_id')
    def _compute_is_overridden(self):
        for progress in self:
            progress.is_overridden = bool(progress.override_user_id)

    @api.depends('applicant_id.partner_name', 'selection_stage_id.name')
    def _compute_display_name(self):
        for progress in self:
            progress.display_name = '%s — %s' % (
                progress.applicant_id.partner_name or progress.applicant_id.display_name or '',
                progress.selection_stage_id.name or '',
            )

    @api.constrains('state', 'remarks', 'is_mandatory')
    def _check_override_remarks(self):
        """Remarks are enforced here rather than by a view attribute, so an
        override through the ORM or an API call cannot skip them either."""
        for progress in self:
            if progress.override_user_id and not (progress.remarks or '').strip():
                raise ValidationError(_(
                    "Overriding the result of '%(stage)s' needs a remark saying why.",
                    stage=progress.selection_stage_id.name,
                ))

    # ------------------------------------------------------------------
    # Gating
    # ------------------------------------------------------------------
    def _blocking_predecessors(self):
        """Mandatory stages before this one that are not yet past.

        Returns the records rather than a boolean so callers can name them in
        the error — "you cannot start the interview" is not an actionable
        message, "the assessment is still pending" is.
        """
        self.ensure_one()
        return self.applicant_id.stage_progress_ids.filtered(
            lambda p: p.is_mandatory
            and (p.sequence, p.id) < (self.sequence, self.id)
            and p.state not in CLEARED_STATES
        )

    def _assert_openable(self):
        for progress in self:
            blockers = progress._blocking_predecessors()
            if blockers:
                raise UserError(_(
                    "'%(stage)s' cannot start yet. These mandatory stages come first and are not "
                    "cleared: %(blockers)s.",
                    stage=progress.selection_stage_id.name,
                    blockers=', '.join(blockers.mapped('selection_stage_id.name')),
                ))

    # ------------------------------------------------------------------
    # Transitions
    # ------------------------------------------------------------------
    def action_start(self):
        self._assert_openable()
        for progress in self:
            if progress.state in CLOSED_STATES:
                raise UserError(_(
                    "'%(stage)s' is already closed. Move the candidate back to it first.",
                    stage=progress.selection_stage_id.name,
                ))
            progress.write({
                'state': 'in_progress',
                'started_on': progress.started_on or fields.Datetime.now(),
            })
            progress.applicant_id._sync_pipeline_stage(progress)
        return True

    def action_clear(self):
        self._assert_openable()
        for progress in self:
            progress._close('cleared')
        return True

    def action_fail(self):
        for progress in self:
            progress._close('failed')
            # Failing a mandatory stage ends the application, subject to review.
            # Optional stages record the result and the candidate carries on.
            if progress.is_mandatory:
                progress.applicant_id._refuse_for_failed_stage(progress)
        return True

    def action_skip(self):
        for progress in self:
            if progress.is_mandatory:
                raise UserError(_(
                    "'%(stage)s' is mandatory, so it cannot be skipped. Override the result "
                    "instead, which asks for a reason and is recorded.",
                    stage=progress.selection_stage_id.name,
                ))
            progress._close('skipped')
        return True

    def action_mark_not_applicable(self):
        for progress in self:
            if progress.is_mandatory:
                raise UserError(_(
                    "'%(stage)s' is mandatory, so it always applies.",
                    stage=progress.selection_stage_id.name,
                ))
            progress._close('not_applicable')
        return True

    def _close(self, state):
        self.ensure_one()
        self.write({'state': state, 'closed_on': fields.Datetime.now()})
        self.applicant_id._on_stage_closed(self)

    def action_override_cleared(self):
        """Force a failed stage to cleared. Restricted, and always recorded."""
        if not self.env.user.has_group('hr_recruitment.group_hr_recruitment_manager'):
            raise UserError(_("Only a recruitment administrator can override a stage result."))
        for progress in self:
            if not (progress.remarks or '').strip():
                raise UserError(_(
                    "Write a remark explaining the override of '%(stage)s' first.",
                    stage=progress.selection_stage_id.name,
                ))
            previous = dict(PROGRESS_STATES).get(progress.state, progress.state)
            progress.write({
                'state': 'cleared',
                'closed_on': fields.Datetime.now(),
                'override_user_id': self.env.user.id,
                'override_date': fields.Datetime.now(),
            })
            progress.applicant_id.message_post(body=_(
                "Stage <b>%(stage)s</b> overridden from <b>%(previous)s</b> to <b>Cleared</b>."
                "<br/>Reason: %(reason)s",
                stage=progress.selection_stage_id.name,
                previous=previous,
                reason=progress.remarks,
            ))
        return True

    def action_reopen(self):
        """Move a candidate back to a stage they had already finished."""
        if not self.env.user.has_group('hr_recruitment.group_hr_recruitment_user'):
            raise UserError(_("Only a recruitment officer can move a candidate back a stage."))
        for progress in self:
            progress.write({'state': 'in_progress', 'closed_on': False})
            progress.applicant_id._sync_pipeline_stage(progress)
            progress.applicant_id.message_post(body=_(
                "Candidate moved back to <b>%(stage)s</b>.",
                stage=progress.selection_stage_id.name,
            ))
        return True
