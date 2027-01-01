from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from .assessment_question_bank import OBJECTIVE_TYPES


class AssessmentAnswer(models.Model):
    """One candidate answer, and the mark it earned.

    `awarded_marks` is computed rather than written: for an objective question
    it comes from comparing the chosen options against the key, and for a
    subjective one it is the latest manual mark. Either way the number on the
    answer is derived from something auditable instead of being typed straight
    onto the record.
    """
    _name = 'etp.assessment.answer'
    _description = 'Assessment Answer'
    _order = 'assessment_id, sequence, id'

    assessment_id = fields.Many2one(
        'etp.assessment', required=True, ondelete='cascade', index=True)
    question_id = fields.Many2one(
        'etp.assessment.template.question', string="Question", required=True,
        ondelete='restrict', index=True)
    sequence = fields.Integer(default=10)

    prompt = fields.Html(related='question_id.prompt', string="Question")
    question_type = fields.Selection(related='question_id.question_type', store=True)
    is_objective = fields.Boolean(related='question_id.is_objective', store=True)
    marks = fields.Float(related='question_id.marks', store=True, string="Out Of")
    negative_marks = fields.Float(related='question_id.negative_marks')

    selected_option_ids = fields.Many2many(
        'etp.assessment.template.option', string="Selected Options",
        domain="[('question_id', '=', question_id)]")
    text_answer = fields.Text(string="Answer")

    awarded_marks = fields.Float(compute='_compute_awarded_marks', store=True)
    is_correct = fields.Boolean(compute='_compute_awarded_marks', store=True)
    is_evaluated = fields.Boolean(compute='_compute_awarded_marks', store=True)

    mark_ids = fields.One2many(
        'etp.assessment.manual.mark', 'answer_id', string="Manual Marks")
    evaluator_remarks = fields.Text(compute='_compute_awarded_marks', store=True)

    applicant_id = fields.Many2one(related='assessment_id.applicant_id', store=True, index=True)
    company_id = fields.Many2one(related='assessment_id.company_id', store=True, index=True)

    @api.depends('selected_option_ids', 'question_type', 'marks', 'negative_marks',
                 'mark_ids.marks', 'mark_ids.remarks', 'assessment_id.submitted_on')
    def _compute_awarded_marks(self):
        for answer in self:
            if answer.question_type in OBJECTIVE_TYPES:
                answer._compute_objective()
            else:
                answer._compute_subjective()

    def _compute_objective(self):
        """Arithmetic, no opinion: compare the selection against the key."""
        self.ensure_one()
        if not self.assessment_id.submitted_on:
            self.awarded_marks = 0.0
            self.is_correct = False
            self.is_evaluated = False
            self.evaluator_remarks = False
            return
        correct = self.question_id.option_ids.filtered('is_correct')
        chosen = self.selected_option_ids
        self.is_evaluated = True
        self.evaluator_remarks = False
        if not chosen:
            # Unanswered is not wrong: negative marking punishes a guess, not a
            # blank, which is the convention candidates are briefed on.
            self.awarded_marks = 0.0
            self.is_correct = False
            return
        exact = chosen == correct
        self.is_correct = exact
        self.awarded_marks = self.marks if exact else -self.negative_marks

    def _compute_subjective(self):
        """The latest manual mark, or nothing yet."""
        self.ensure_one()
        latest = self.mark_ids.sorted(key=lambda m: (m.create_date or m.id, m.id))[-1:]
        self.is_evaluated = bool(latest)
        self.awarded_marks = latest.marks if latest else 0.0
        self.is_correct = bool(latest) and latest.marks >= (self.marks / 2 if self.marks else 0)
        self.evaluator_remarks = latest.remarks if latest else False

    def _score_objective(self):
        """Nudge the stored computes after submission.

        The compute already depends on submitted_on, so this only exists to make
        the ordering explicit at the call site in action_submit.
        """
        self.invalidate_recordset(['awarded_marks', 'is_correct', 'is_evaluated'])
        self.modified(['awarded_marks', 'is_correct', 'is_evaluated'])
        return True

    def action_open_marking(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _("Mark Answer"),
            'res_model': 'etp.assessment.manual.mark',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_answer_id': self.id},
        }


class AssessmentManualMark(models.Model):
    """A mark a person gave a subjective answer.

    Append-only by design: re-marking adds a row rather than editing one, so the
    history your brief asks for is a side effect of how marks are stored rather
    than something a separate audit log has to be trusted to capture.
    """
    _name = 'etp.assessment.manual.mark'
    _description = 'Manual Assessment Mark'
    _order = 'answer_id, create_date desc, id desc'

    answer_id = fields.Many2one(
        'etp.assessment.answer', required=True, ondelete='cascade', index=True)
    assessment_id = fields.Many2one(
        related='answer_id.assessment_id', store=True, index=True)
    marks = fields.Float(required=True)
    max_marks = fields.Float(related='answer_id.marks', string="Out Of")
    remarks = fields.Text(help="Feedback on this answer. Internal — candidates do not see it.")
    evaluator_id = fields.Many2one(
        'res.users', string="Evaluator", required=True, readonly=True,
        default=lambda self: self.env.user)
    company_id = fields.Many2one(related='answer_id.company_id', store=True, index=True)

    _marks_not_negative = models.Constraint(
        'CHECK (marks >= 0)',
        "A mark cannot be negative. Award zero instead.",
    )

    @api.constrains('marks')
    def _check_within_max(self):
        for mark in self:
            if mark.answer_id.marks and mark.marks > mark.answer_id.marks:
                raise ValidationError(_(
                    "%(given)s is more than the %(max)s this question is worth.",
                    given=mark.marks, max=mark.answer_id.marks))

    @api.model_create_multi
    def create(self, vals_list):
        marks = super().create(vals_list)
        for mark in marks:
            assessment = mark.assessment_id
            mark._assert_may_evaluate(assessment)
            assessment.message_post(body=_(
                "<b>%(q)s</b> marked %(given)s / %(max)s by %(who)s.",
                q=mark.answer_id.question_id.name, given=mark.marks,
                max=mark.answer_id.marks, who=mark.evaluator_id.name))
            # The last mark may be the one that completes the paper.
            assessment._resolve_result()
        return marks

    def _assert_may_evaluate(self, assessment):
        """Only the assigned POC or a recruitment manager may award marks, and
        only while the attempt is open for evaluation."""
        user = self.env.user
        if user.has_group('hr_recruitment.group_hr_recruitment_manager'):
            return
        if assessment.poc_user_id and assessment.poc_user_id != user:
            raise UserError(_(
                "This attempt is assigned to %(who)s for marking.",
                who=assessment.poc_user_id.name))
        if not user.has_group('etp_recruitment_suite.group_assessment_poc'):
            raise UserError(_("You are not set up to mark assessments."))
        if assessment.result_state in ('passed', 'failed'):
            raise UserError(_(
                "This result has already been published. Void the attempt for reassessment "
                "instead of changing a published mark."))

    def write(self, vals):
        raise UserError(_(
            "Marks are not edited. Add a new mark for this answer instead — the history of who "
            "awarded what has to stay readable."))

    def unlink(self):
        if not self.env.user.has_group('hr_recruitment.group_hr_recruitment_manager'):
            raise UserError(_("Only a recruitment administrator can remove a mark."))
        return super().unlink()
