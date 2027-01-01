from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

STAGE_TYPES = [
    ('screening', 'Application Screening'),
    ('telephonic', 'Telephonic Round'),
    ('assessment', 'Assessment'),
    ('interview', 'Interview'),
    ('hr_discussion', 'HR Discussion'),
    ('final_approval', 'Final Approval'),
    ('offer', 'Offer Letter'),
    ('other', 'Other'),
]

# The selection process is a fixed set of steps. HR turns the ones a position
# needs on and leaves the rest off, rather than inventing a pipeline per job —
# which keeps every position's process comparable and the reporting honest.
# (code, label, sequence, enabled by default, mandatory, passing criteria)
FIXED_STAGES = [
    ('screening', 'Application Screening', 10, True, True, 'none'),
    ('telephonic', 'Telephonic Round', 20, True, False, 'none'),
    ('assessment', 'Assessment', 30, True, False, 'score'),
    ('interview', 'Interview', 40, True, True, 'score'),
    ('hr_discussion', 'HR Discussion', 60, False, False, 'none'),
    ('final_approval', 'Final Approval', 70, True, True, 'none'),
    ('offer', 'Offer Letter', 80, True, True, 'none'),
]

# Which shared column each step runs in. Assessment and Interview belong to
# their engine modules, which ship and own those columns; the rest come with
# this module. Nothing here creates a column per job position.
GLOBAL_STAGE_XMLIDS = {
    'screening': 'etp_recruitment_suite.stage_screening',
    'telephonic': 'etp_recruitment_suite.stage_telephonic',
    'assessment': 'etp_recruitment_suite.stage_assessment',
    'interview': 'etp_recruitment_suite.stage_interview',
    'hr_discussion': 'etp_recruitment_suite.stage_hr_discussion',
    'final_approval': 'etp_recruitment_suite.stage_final_approval',
    'offer': 'etp_recruitment_suite.stage_offer',
}

PASSING_CRITERIA = [
    ('none', 'No scoring'),
    ('score', 'Minimum score'),
    ('recommendation', 'Interviewer recommendation'),
    ('manual', 'Manual decision'),
]


class HrJobSelectionStage(models.Model):
    """One step of a job position's selection process.

    This is configuration, not progress: it says what the step is and what
    clears it. Where a given candidate stands is hr.applicant.stage.progress,
    which has a different lifetime and must not share a table with this.

    Deliberately ignorant of assessments and interviews. A stage declares its
    `stage_type` and nothing more; the engine modules add their own link field
    here by inheritance so the dependency graph stays one-directional.
    """
    _name = 'hr.job.selection.stage'
    _description = 'Job Position Selection Stage'
    _order = 'job_id, sequence, id'

    job_id = fields.Many2one(
        'hr.job', string="Job Position", required=True, ondelete='cascade', index=True)
    # Read from the shared column: the step is the same step everywhere, so a
    # per-job copy of its name was eight rows of the word "Assessment" waiting
    # to drift apart.
    name = fields.Char(related='recruitment_stage_id.name', readonly=True, store=True)
    stage_type = fields.Selection(
        STAGE_TYPES, required=True, default='screening', index=True,
        help="Drives which configuration the stage offers and which engine runs it.")
    sequence = fields.Integer(default=10, help="Order the candidate walks the stages in.")
    is_enabled = fields.Boolean(
        string="Enabled", default=True,
        help="Turn a step off and candidates for this position skip it entirely — no progress "
             "row is created and nothing waits on it.")
    is_mandatory = fields.Boolean(
        string="Mandatory", default=True,
        help="A candidate cannot reach a later stage until every mandatory stage before it is "
             "cleared. Non-mandatory stages never block.")
    poc_user_id = fields.Many2one(
        'res.users', string="Responsible / POC",
        help="Owns this stage. Activities raised for the stage are assigned here by default.")
    passing_criteria = fields.Selection(
        PASSING_CRITERIA, required=True, default='none',
        help="How the stage result is decided.")
    min_passing_score = fields.Float(
        string="Minimum Score",
        help="Only meaningful when the passing criteria is a minimum score.")
    description = fields.Text(
        help="Shown to the stage owner, and to the candidate where the stage is candidate-facing.")
    active = fields.Boolean(default=True)
    company_id = fields.Many2one(related='job_id.company_id', store=True, index=True)

    # The native kanban column this stage drives. Keeping hr.applicant.stage_id
    # as the position of record is what lets the stock pipeline, filters and
    # recruitment reports keep working untouched.
    # One shared column per step type, used by every position. Candidates from
    # different jobs sit in the same column, which is what makes cross-position
    # reporting possible and keeps the kanban to eight columns instead of eight
    # per position.
    # Derived from the step type, never typed in. It used to be a plain required
    # field, which broke on save: the column is not rendered in the Selection
    # Process list, so the web client had nothing to send back and the create
    # arrived without it. Computing it removes the round-trip entirely —
    # precompute because a stored compute otherwise runs after the INSERT, and
    # the not-null constraint fires first.
    recruitment_stage_id = fields.Many2one(
        'hr.recruitment.stage', string="Pipeline Column", ondelete='restrict',
        compute='_compute_recruitment_stage_id', store=True, required=True,
        precompute=True, copy=False, readonly=True,
        help="The shared recruitment stage candidates sit in while on this step.")

    progress_count = fields.Integer(compute='_compute_progress_count', string="Candidates")

    _min_score_positive = models.Constraint(
        'CHECK (min_passing_score >= 0)',
        "A minimum passing score cannot be negative.",
    )
    _one_stage_type_per_job = models.Constraint(
        'UNIQUE(job_id, stage_type)',
        "Each step appears once per job position. Enable or disable it rather than adding "
        "a second one — multiple interview rounds live under the Interview step.",
    )

    @api.depends('name', 'stage_type')
    def _compute_display_name(self):
        labels = dict(STAGE_TYPES)
        for stage in self:
            stage.display_name = '%s (%s)' % (stage.name, labels.get(stage.stage_type, ''))

    def _compute_progress_count(self):
        """Zero until etp_applicant_extension is installed, which is a valid state:
        the spine is useful and testable on its own."""
        model = self.env.get('hr.applicant.stage.progress')
        if model is None:
            self.progress_count = 0
            return
        counts = dict(model._read_group(
            [('selection_stage_id', 'in', self.ids)], ['selection_stage_id'], ['__count'],
        ))
        for stage in self:
            stage.progress_count = counts.get(stage, 0)

    @api.constrains('passing_criteria', 'min_passing_score')
    def _check_min_passing_score(self):
        for stage in self:
            if stage.passing_criteria == 'score' and stage.min_passing_score <= 0:
                raise ValidationError(_(
                    "Stage '%(stage)s' passes on a minimum score, so the score has to be above "
                    "zero. Set a score, or change the passing criteria.",
                    stage=stage.name,
                ))

    @api.model
    def seat_shared_columns(self):
        """Put the shared columns in the order a candidate walks them.

        Called from a data file so it runs on every update, not just install:
        the engines reassert their own sequences whenever they are upgraded.
        """
        for index, (stage_type, _label, *_rest) in enumerate(FIXED_STAGES, start=1):
            column = self._global_stage_for_type(stage_type)
            if column and column.sequence != index * 10:
                column.sequence = index * 10
        return True

    @api.model
    def _global_stage_for_type(self, stage_type):
        """The shared pipeline column for a step type.

        Looked up by the data record each module ships, so the assessment and
        interview engines keep owning their own columns and this module does not
        create a second "Assessment" beside theirs.
        """
        xmlid = GLOBAL_STAGE_XMLIDS.get(stage_type)
        if not xmlid:
            return self.env['hr.recruitment.stage']
        return self.env.ref(xmlid, raise_if_not_found=False) \
            or self.env['hr.recruitment.stage']

    @api.depends('stage_type')
    def _compute_recruitment_stage_id(self):
        """Point the step at the shared column for its type."""
        for stage in self:
            stage.recruitment_stage_id = self._global_stage_for_type(stage.stage_type)

    @api.constrains('recruitment_stage_id', 'stage_type')
    def _check_recruitment_stage_id(self):
        """Catch a step whose shared column is missing with a message that says
        which module is absent, rather than a bare not-null violation."""
        labels = dict(STAGE_TYPES)
        for stage in self:
            if stage.recruitment_stage_id:
                continue
            raise ValidationError(_(
                "There is no pipeline column for the '%(step)s' step. Its module looks to be "
                "uninstalled — expected %(xmlid)s.",
                step=labels.get(stage.stage_type, stage.stage_type),
                xmlid=GLOBAL_STAGE_XMLIDS.get(stage.stage_type, '?')))

    def action_view_candidates(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _("Candidates at %s", self.name),
            'res_model': 'hr.applicant.stage.progress',
            'view_mode': 'tree,form',
            'domain': [('selection_stage_id', '=', self.id)],
        }
