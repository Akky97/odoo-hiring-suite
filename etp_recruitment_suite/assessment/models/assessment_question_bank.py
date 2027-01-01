from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

QUESTION_TYPES = [
    ('single_choice', 'Single Choice'),
    ('multiple_choice', 'Multiple Choice'),
    ('true_false', 'True / False'),
    ('short_answer', 'Short Answer'),
    ('long_answer', 'Long Answer'),
    ('coding', 'Coding Question'),
]

# Which types a machine can mark without an opinion. Everything else needs a
# person, which is the whole reason the manual-mark model exists.
OBJECTIVE_TYPES = ('single_choice', 'multiple_choice', 'true_false')

DIFFICULTIES = [
    ('easy', 'Easy'),
    ('medium', 'Medium'),
    ('hard', 'Hard'),
]


class AssessmentQuestionBank(models.Model):
    """A reusable question, independent of any one question paper.

    Keeping the bank separate from the papers is what makes "add questions from
    the question bank or create new ones" possible without the two drifting:
    a paper copies a bank question in, so editing the bank afterwards cannot
    silently rewrite a paper candidates have already sat.
    """
    _name = 'etp.assessment.question.bank'
    _description = 'Assessment Question Bank'
    _order = 'topic, difficulty, id'
    _rec_name = 'name'

    name = fields.Char(string="Reference", required=True,
                       help="Short label for finding this question again.")
    prompt = fields.Html(string="Question", required=True, sanitize=True)
    question_type = fields.Selection(QUESTION_TYPES, required=True, default='single_choice')
    is_objective = fields.Boolean(compute='_compute_is_objective', store=True)
    topic = fields.Char(string="Subject / Topic", index=True)
    difficulty = fields.Selection(DIFFICULTIES, default='medium', required=True, index=True)
    marks = fields.Float(default=1.0, required=True)
    negative_marks = fields.Float(
        default=0.0,
        help="Deducted for a wrong answer. Enter a positive number; it is subtracted.")
    option_ids = fields.One2many(
        'etp.assessment.question.bank.option', 'question_id', string="Answer Options", copy=True)
    explanation = fields.Html(
        sanitize=True,
        help="Why the correct answer is correct. Never shown to candidates.")
    skills = fields.Char(help="Comma-separated skills this question probes.")
    active = fields.Boolean(default=True)
    company_id = fields.Many2one(
        'res.company', default=lambda self: self.env.company, index=True)

    _marks_positive = models.Constraint(
        'CHECK (marks > 0)',
        "A question has to be worth more than zero marks.",
    )
    _negative_marks_positive = models.Constraint(
        'CHECK (negative_marks >= 0)',
        "Enter negative marking as a positive number — it is subtracted, not added.",
    )

    @api.depends('question_type')
    def _compute_is_objective(self):
        for question in self:
            question.is_objective = question.question_type in OBJECTIVE_TYPES

    @api.onchange('question_type')
    def _onchange_question_type_true_false(self):
        """True/False is a two-option single choice. Pre-filling the options
        saves the author typing them and keeps scoring on one code path."""
        if self.question_type == 'true_false' and not self.option_ids:
            self.option_ids = [
                fields.Command.create({'name': 'True', 'is_correct': True, 'sequence': 10}),
                fields.Command.create({'name': 'False', 'is_correct': False, 'sequence': 20}),
            ]

    @api.constrains('question_type', 'option_ids')
    def _check_options(self):
        for question in self:
            if not question.is_objective:
                continue
            options = question.option_ids
            if len(options) < 2:
                raise ValidationError(_(
                    "'%(q)s' is a choice question, so it needs at least two options.",
                    q=question.name))
            correct = options.filtered('is_correct')
            if not correct:
                raise ValidationError(_(
                    "Mark which option is correct for '%(q)s'.", q=question.name))
            if question.question_type in ('single_choice', 'true_false') and len(correct) > 1:
                raise ValidationError(_(
                    "'%(q)s' allows one answer, but %(n)s options are marked correct.",
                    q=question.name, n=len(correct)))


class AssessmentQuestionBankOption(models.Model):
    _name = 'etp.assessment.question.bank.option'
    _description = 'Assessment Question Bank Option'
    _order = 'question_id, sequence, id'

    question_id = fields.Many2one(
        'etp.assessment.question.bank', required=True, ondelete='cascade', index=True)
    name = fields.Char(string="Option", required=True)
    sequence = fields.Integer(default=10)
    is_correct = fields.Boolean(string="Correct")
