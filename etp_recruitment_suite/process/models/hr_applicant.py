from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .hr_applicant_stage_progress import CLEARED_STATES


class HrApplicant(models.Model):
    _inherit = 'hr.applicant'

    stage_progress_ids = fields.One2many(
        'hr.applicant.stage.progress', 'applicant_id', string="Stage Progress", copy=False)

    current_progress_id = fields.Many2one(
        'hr.applicant.stage.progress', compute='_compute_progress_positions',
        string="Current Stage", store=False)
    previous_progress_id = fields.Many2one(
        'hr.applicant.stage.progress', compute='_compute_progress_positions',
        string="Previous Stage", store=False)
    next_progress_id = fields.Many2one(
        'hr.applicant.stage.progress', compute='_compute_progress_positions',
        string="Next Stage", store=False)
    current_stage_poc_id = fields.Many2one(
        'res.users', compute='_compute_progress_positions', string="Assigned POC", store=False)

    selection_progress = fields.Float(
        compute='_compute_selection_progress', string="Progress (%)",
        help="Share of configured stages the candidate is past.")
    stage_progress_count = fields.Integer(compute='_compute_selection_progress')
    telephonic_round_open = fields.Boolean(compute='_compute_telephonic_round_open')

    # ------------------------------------------------------------------
    # Computes
    # ------------------------------------------------------------------
    @api.depends('stage_progress_ids.state', 'stage_progress_ids.sequence')
    def _compute_progress_positions(self):
        for applicant in self:
            ordered = applicant.stage_progress_ids.sorted(key=lambda p: (p.sequence, p.id))
            current = ordered.filtered(lambda p: p.state == 'in_progress')[:1]
            if not current:
                current = ordered.filtered(lambda p: p.state == 'pending')[:1]
            applicant.current_progress_id = current
            if current:
                index = list(ordered).index(current)
                applicant.previous_progress_id = ordered[index - 1] if index else False
                applicant.next_progress_id = ordered[index + 1] if index + 1 < len(ordered) else False
                applicant.current_stage_poc_id = (
                    current.poc_user_id or current.selection_stage_id.poc_user_id)
            else:
                # Nothing open: either finished or refused. The last closed row
                # is the useful "previous", and there is no next.
                applicant.previous_progress_id = ordered[-1:] if ordered else False
                applicant.next_progress_id = False
                applicant.current_stage_poc_id = False

    @api.depends('stage_progress_ids.state')
    def _compute_selection_progress(self):
        for applicant in self:
            rows = applicant.stage_progress_ids
            applicant.stage_progress_count = len(rows)
            past = rows.filtered(lambda p: p.state in CLEARED_STATES)
            applicant.selection_progress = (len(past) / len(rows) * 100) if rows else 0.0

    @api.depends('stage_progress_ids.state', 'stage_progress_ids.stage_type', 'active')
    def _compute_telephonic_round_open(self):
        """Whether there is a call still to make.

        A refused application is archived but still readable, and its later
        steps stay pending — so without the active check it keeps offering a
        telephonic round that the gate would refuse to open anyway. Offering
        a button whose only outcome is an error is worse than not offering it.
        """
        for applicant in self:
            applicant.telephonic_round_open = bool(applicant.active) and bool(
                applicant.stage_progress_ids.filtered(
                    lambda p: p.stage_type == 'telephonic'
                    and p.state in ('pending', 'in_progress')))

    # ------------------------------------------------------------------
    # Generation
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        """A candidate applying to a position starts that position's process.

        Generating on create rather than leaving it to a button is what makes
        the walk continuous: without rows there is nothing for the screening
        result to settle, so the telephonic round can never open and the
        candidate stops at a step nobody can see.
        """
        applicants = super().create(vals_list)
        applicants._generate_selection_process()
        return applicants

    def write(self, vals):
        res = super().write(vals)
        # A candidate moved onto a position, or onto a different one, picks up
        # that position's steps. Existing rows keep their outcomes.
        if vals.get('job_id'):
            self._generate_selection_process()
        return res

    def action_generate_selection_process(self):
        """Instantiate the job position's configured stages for this candidate.

        The button, which says plainly why nothing happened. The automatic path
        stays quiet instead — see _generate_selection_process.
        """
        for applicant in self:
            if not applicant.job_id:
                raise UserError(_(
                    "Set a job position first — the selection process is configured there."))
            if not applicant.job_id._selection_stages_in_order():
                raise UserError(_(
                    "'%(job)s' has no selection process configured yet. Set one up in the job "
                    "position's Selection Process tab.", job=applicant.job_id.name))
        return self._generate_selection_process()

    def _generate_selection_process(self):
        """Create the missing progress rows. Idempotent, and never raises.

        Silence is deliberate here: this runs on every applicant create, and a
        candidate captured before anyone configured the position must still
        save. The button above is where a person gets told what is missing.
        """
        rows = []
        for applicant in self:
            if not applicant.job_id:
                continue
            stages = applicant.job_id._selection_stages_in_order()
            if not stages:
                continue
            new_stages = stages - applicant.stage_progress_ids.mapped('selection_stage_id')
            rows += [{
                'applicant_id': applicant.id,
                'selection_stage_id': stage.id,
                'poc_user_id': stage.poc_user_id.id or False,
            } for stage in new_stages]
        if rows:
            self.env['hr.applicant.stage.progress'].create(rows)
        return True

    # ------------------------------------------------------------------
    # Hooks called by the progress rows
    # ------------------------------------------------------------------
    def _sync_pipeline_stage(self, progress):
        """Keep hr.applicant.stage_id in step with the configured stage.

        This is the whole reason the spine maps onto hr.recruitment.stage: the
        stock kanban moves with the workflow instead of drifting out of step
        with it.
        """
        self.ensure_one()
        column = progress.selection_stage_id.recruitment_stage_id
        if column and self.stage_id != column:
            self.stage_id = column

    def _on_stage_closed(self, progress):
        """Open the next stage once the one before it is past."""
        self.ensure_one()
        if progress.state not in CLEARED_STATES:
            return
        ordered = self.stage_progress_ids.sorted(key=lambda p: (p.sequence, p.id))
        following = ordered.filtered(
            lambda p: (p.sequence, p.id) > (progress.sequence, progress.id)
            and p.state == 'pending')[:1]
        if following and not following._blocking_predecessors():
            # Through action_start, not a direct write: starting a stage is what
            # hands out the assessment or opens the interview sitting, and the
            # engine modules hook that method. Writing the state behind its back
            # advanced the candidate but left the stage with nothing in it.
            following.action_start()
            self.message_post(body=_(
                "Moved to <b>%(stage)s</b>.", stage=following.selection_stage_id.name))

    def _refuse_for_failed_stage(self, progress):
        """A failed mandatory stage ends the application — reversibly.

        Archiving rather than deleting, and leaving the progress row intact, is
        what makes the "subject to authorised review" part of the brief possible:
        a manager can override the stage and restore the candidate.
        """
        self.ensure_one()
        self.message_post(body=_(
            "Failed the mandatory stage <b>%(stage)s</b>. Application refused, pending review.",
            stage=progress.selection_stage_id.name))
        self.write({'active': False})

    # ------------------------------------------------------------------
    # Smart buttons
    # ------------------------------------------------------------------
    def action_open_telephonic_round(self):
        """The screening call, from the applicant form.

        Opened against the open telephonic step rather than created blind, so
        the wizard's Pass actually clears something.
        """
        self.ensure_one()
        progress = self.stage_progress_ids.filtered(
            lambda p: p.stage_type == 'telephonic'
            and p.state in ('pending', 'in_progress'))[:1]
        if not progress:
            raise UserError(_(
                "There is no open telephonic round for %(who)s. Either the step is switched off "
                "for this position, or it has already been decided.",
                who=self.partner_name or _("this candidate")))
        return {
            'type': 'ir.actions.act_window',
            'name': _("Telephonic Round"),
            'res_model': 'etp.telephonic.round.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_applicant_id': self.id,
                'default_progress_id': progress.id,
            },
        }

    def action_open_stage_history(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _("Stage History"),
            'res_model': 'hr.applicant.stage.progress',
            'view_mode': 'list,form',
            'domain': [('applicant_id', '=', self.id)],
            'context': {'default_applicant_id': self.id},
        }
