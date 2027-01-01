from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

INTERVIEW_TYPES = [
    ('technical', 'Technical Interview'),
    ('hr', 'HR Interview'),
    ('managerial', 'Managerial Interview'),
    ('functional', 'Functional Interview'),
    ('final', 'Final Interview'),
    ('other', 'Other'),
]

INTERVIEW_MODES = [
    ('face_to_face', 'Face-to-Face'),
    ('video', 'Video Call'),
    ('telephonic', 'Telephonic'),
]

# How several interviewers' verdicts become one round score.
SCORE_METHODS = [
    ('average', 'Average of all evaluations'),
    ('weighted', 'Weighted by criterion weight'),
    ('lowest', 'Lowest evaluation'),
    ('manual', 'Decided by the recruitment manager'),
]


class HrJobInterviewRound(models.Model):
    """One interview round on a job position.

    Several rounds per position is the normal case, not an edge case: technical,
    then technical manager, then HR, then management, each with a different
    panel. Which is why the panel is per round rather than per position.
    """
    _name = 'hr.job.interview.round'
    _description = 'Job Position Interview Round'
    _order = 'job_id, sequence, id'
    _rec_name = 'display_name'

    job_id = fields.Many2one(
        'hr.job', string="Job Position", required=True, ondelete='cascade', index=True)
    name = fields.Char(string="Round Name", required=True, translate=True)
    sequence = fields.Integer(string="Round No.", default=1, index=True)
    interview_type = fields.Selection(
        INTERVIEW_TYPES, required=True, default='technical', index=True)
    interview_mode = fields.Selection(
        INTERVIEW_MODES, required=True, default='video',
        help="Video rounds get a Google Meet link when they are scheduled.")
    duration_minutes = fields.Integer(string="Duration (Minutes)", default=45)

    interviewer_ids = fields.Many2many(
        'res.users', 'hr_job_interview_round_user_rel', 'round_id', 'user_id',
        string="Interviewers",
        help="Everyone who may interview on this round.")
    panel_ids = fields.One2many(
        'hr.job.interview.round.interviewer', 'round_id', string="Panel",
        help="The ordered panel, when the order they interview in matters.")
    coordinator_id = fields.Many2one(
        'res.users', string="Interview Coordinator",
        help="Arranges the sitting and chases the evaluations.")

    instructions = fields.Text(help="Briefing for the panel, and for the candidate where relevant.")
    criterion_ids = fields.Many2many(
        'etp.interview.criterion', string="Evaluation Criteria",
        help="What this round scores on. Left empty, every active criterion is used.")
    score_method = fields.Selection(SCORE_METHODS, default='average', required=True)

    passing_criteria = fields.Selection(
        [('none', 'No scoring'), ('score', 'Minimum score'),
         ('recommendation', 'Interviewer recommendation')],
        default='score', required=True)
    min_passing_score = fields.Float(string="Minimum Score", default=6.0)
    is_mandatory = fields.Boolean(string="Mandatory", default=True)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one(related='job_id.company_id', store=True, index=True)

    schedule_count = fields.Integer(compute='_compute_schedule_count')

    _duration_positive = models.Constraint(
        'CHECK (duration_minutes > 0)', "An interview has to last longer than zero minutes.")

    @api.depends('name', 'sequence', 'interview_type')
    def _compute_display_name(self):
        labels = dict(INTERVIEW_TYPES)
        for round_ in self:
            round_.display_name = _(
                "Round %(n)s — %(name)s (%(type)s)",
                n=round_.sequence, name=round_.name,
                type=labels.get(round_.interview_type, ''))

    def _compute_schedule_count(self):
        counts = dict(self.env['etp.interview.schedule']._read_group(
            [('round_id', 'in', self.ids)], ['round_id'], ['__count'],
        ))
        for round_ in self:
            round_.schedule_count = counts.get(round_, 0)

    @api.constrains('passing_criteria', 'min_passing_score')
    def _check_min_score(self):
        for round_ in self:
            if round_.passing_criteria == 'score' and round_.min_passing_score <= 0:
                raise ValidationError(_(
                    "Round '%(name)s' passes on a minimum score, so set a score above zero.",
                    name=round_.name))

    def _effective_criteria(self):
        """Criteria this round scores on, falling back to every active one."""
        self.ensure_one()
        return self.criterion_ids or self.env['etp.interview.criterion'].search(
            [('active', '=', True)])

    def _all_interviewers(self):
        """Everyone who may interview, from both the flat list and the panel."""
        self.ensure_one()
        return self.interviewer_ids | self.panel_ids.mapped('user_id')

    def _next_round(self):
        """The round after this one on the same position, if there is one."""
        self.ensure_one()
        rounds = self.job_id.interview_round_ids.filtered('active').sorted(
            key=lambda r: (r.sequence, r.id))
        return rounds.filtered(
            lambda r: (r.sequence, r.id) > (self.sequence, self.id))[:1]

    def action_open_scheduler(self):
        """Book this round for whoever is eligible."""
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _("Schedule %(round)s", round=self.name),
            'res_model': 'etp.interview.schedule.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_job_id': self.job_id.id,
                'default_round_id': self.id,
            },
        }

    def action_view_schedules(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _("Interviews"),
            'res_model': 'etp.interview.schedule',
            'view_mode': 'tree,calendar,form',
            'domain': [('round_id', '=', self.id)],
        }


class HrJobInterviewRoundInterviewer(models.Model):
    """A named seat on a round's panel, in order."""
    _name = 'hr.job.interview.round.interviewer'
    _description = 'Interview Panel Member'
    _order = 'round_id, sequence, id'

    round_id = fields.Many2one(
        'hr.job.interview.round', required=True, ondelete='cascade', index=True)
    user_id = fields.Many2one('res.users', string="Interviewer", required=True)
    sequence = fields.Integer(default=10)
    role = fields.Char(help="What this seat covers — e.g. systems design, culture fit.")
    is_required = fields.Boolean(
        string="Evaluation Required", default=True,
        help="The round cannot close until this interviewer has filed an evaluation.")

    _unique_member = models.Constraint(
        'UNIQUE(round_id, user_id)', "That interviewer is already on this panel.")
