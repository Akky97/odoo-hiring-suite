from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from .interview_schedule import RECOMMENDATIONS

EVALUATION_STATES = [
    ('draft', 'Draft'),
    ('submitted', 'Submitted'),
]


class InterviewEvaluation(models.Model):
    """One interviewer's view of one sitting.

    Stored per interviewer, never merged, so a dissenting panel member's score
    survives into the record instead of being averaged away before anyone reads it.
    """
    _name = 'etp.interview.evaluation'
    _description = 'Interview Evaluation'
    _inherit = ['mail.thread']
    _order = 'schedule_id, id'
    _rec_name = 'display_name'

    schedule_id = fields.Many2one(
        'etp.interview.schedule', required=True, ondelete='cascade', index=True)
    interviewer_id = fields.Many2one(
        'res.users', string="Interviewer", required=True, index=True,
        default=lambda self: self.env.user)
    applicant_id = fields.Many2one(related='schedule_id.applicant_id', store=True, index=True)
    job_id = fields.Many2one(related='schedule_id.job_id', store=True, index=True)
    round_id = fields.Many2one(related='schedule_id.round_id', store=True, index=True)
    company_id = fields.Many2one(related='schedule_id.company_id', store=True, index=True)
    interview_date = fields.Datetime(related='schedule_id.scheduled_start', store=True)

    state = fields.Selection(
        EVALUATION_STATES, default='draft', required=True, index=True, tracking=True)
    score_ids = fields.One2many(
        'etp.interview.evaluation.score', 'evaluation_id', string="Criterion Scores")

    raw_score = fields.Float(compute='_compute_scores', store=True, string="Average")
    weighted_score = fields.Float(compute='_compute_scores', store=True, string="Weighted Score")
    obtained_marks = fields.Float(compute='_compute_scores', store=True)
    max_marks = fields.Float(compute='_compute_scores', store=True)

    overall_rating = fields.Selection(
        [('1', '1 — Poor'), ('2', '2 — Below Average'), ('3', '3 — Average'),
         ('4', '4 — Good'), ('5', '5 — Excellent')],
        string="Overall Rating")
    feedback = fields.Text(string="Interview Feedback")
    strengths = fields.Text()
    weaknesses = fields.Text()
    recommendation = fields.Selection(
        RECOMMENDATIONS, string="Recommendation", tracking=True)

    _one_per_interviewer = models.Constraint(
        'UNIQUE(schedule_id, interviewer_id)',
        "That interviewer already has an evaluation for this sitting.",
    )

    @api.depends('interviewer_id', 'schedule_id.display_name')
    def _compute_display_name(self):
        for evaluation in self:
            evaluation.display_name = '%s — %s' % (
                evaluation.schedule_id.display_name or '', evaluation.interviewer_id.name or '')

    @api.depends('score_ids.score', 'score_ids.weight', 'score_ids.max_score')
    def _compute_scores(self):
        for evaluation in self:
            scores = evaluation.score_ids
            if not scores:
                evaluation.raw_score = evaluation.weighted_score = 0.0
                evaluation.obtained_marks = evaluation.max_marks = 0.0
                continue
            evaluation.obtained_marks = sum(scores.mapped('score'))
            evaluation.max_marks = sum(scores.mapped('max_score'))
            evaluation.raw_score = evaluation.obtained_marks / len(scores)
            total_weight = sum(scores.mapped('weight')) or 1.0
            evaluation.weighted_score = sum(
                score.score * score.weight for score in scores) / total_weight

    @api.model_create_multi
    def create(self, vals_list):
        evaluations = super().create(vals_list)
        evaluations._populate_criteria()
        return evaluations

    def _populate_criteria(self):
        """Lay out the round's criteria as blank rows to score."""
        for evaluation in self:
            if evaluation.score_ids:
                continue
            criteria = evaluation.round_id._effective_criteria()
            self.env['etp.interview.evaluation.score'].create([{
                'evaluation_id': evaluation.id,
                'criterion_id': criterion.id,
                'sequence': criterion.sequence,
                'weight': criterion.weight,
                'max_score': criterion.max_score,
            } for criterion in criteria])

    def _assert_is_mine(self):
        for evaluation in self:
            if self.env.user == evaluation.interviewer_id:
                continue
            if self.env.user.has_group('hr_recruitment.group_hr_recruitment_manager'):
                continue
            raise UserError(_(
                "This evaluation belongs to %(who)s. Interviewers fill in their own.",
                who=evaluation.interviewer_id.name))

    def action_submit(self):
        self._assert_is_mine()
        for evaluation in self:
            if evaluation.state == 'submitted':
                raise UserError(_("This evaluation has already been submitted."))
            if not evaluation.recommendation:
                raise UserError(_("Give a recommendation before submitting."))
            if not evaluation.overall_rating:
                raise UserError(_("Give an overall rating before submitting."))
            # Completeness is judged on the form as a whole, not criterion by
            # criterion. A float has no "unset" — zero is both "not filled in"
            # and "scored zero" — so requiring every criterion to be non-zero
            # made it impossible to submit an honest zero on any one of them.
            # An untouched form is still caught: nothing scored anywhere.
            if evaluation.score_ids and not any(
                    score.score for score in evaluation.score_ids):
                raise UserError(_(
                    "Score the criteria before submitting — none of them are scored yet. "
                    "A zero on a single criterion is fine; a zero on all of them reads as "
                    "an empty form."))
            evaluation.state = 'submitted'
            evaluation.schedule_id.message_post(body=_(
                "%(who)s submitted an evaluation: <b>%(rec)s</b> at %(score).1f.",
                who=evaluation.interviewer_id.name,
                rec=dict(RECOMMENDATIONS).get(evaluation.recommendation),
                score=evaluation.weighted_score))
        return True

    def write(self, vals):
        """A submitted evaluation is closed, so a panel member cannot revise
        their view after seeing what the others said."""
        locked = self.filtered(lambda e: e.state == 'submitted')
        if locked and set(vals) - {'state'}:
            if not self.env.user.has_group('hr_recruitment.group_hr_recruitment_manager'):
                raise UserError(_(
                    "This evaluation has been submitted and can no longer be changed."))
        return super().write(vals)


class InterviewEvaluationScore(models.Model):
    """One criterion's score inside one evaluation.

    Weight and maximum are copied from the criterion at creation, so retuning
    the criteria later does not silently restate past interviews.
    """
    _name = 'etp.interview.evaluation.score'
    _description = 'Interview Criterion Score'
    _order = 'evaluation_id, sequence, id'

    evaluation_id = fields.Many2one(
        'etp.interview.evaluation', required=True, ondelete='cascade', index=True)
    criterion_id = fields.Many2one(
        'etp.interview.criterion', string="Criterion", required=True, ondelete='restrict')
    sequence = fields.Integer(default=10)
    score = fields.Float()
    weight = fields.Float(default=1.0, required=True)
    max_score = fields.Float(default=10.0, required=True)
    remarks = fields.Char()

    _score_not_negative = models.Constraint(
        'CHECK (score >= 0)', "A score cannot be negative.")

    @api.constrains('score', 'max_score')
    def _check_within_max(self):
        for score in self:
            if score.score > score.max_score:
                raise ValidationError(_(
                    "%(given)s is above the maximum of %(max)s for %(criterion)s.",
                    given=score.score, max=score.max_score,
                    criterion=score.criterion_id.name))
