from odoo import fields, models


class InterviewEvaluationCriterion(models.Model):
    """Something interviewers score a candidate on.

    Configuration rather than columns: the six in the brief — technical
    knowledge, communication, problem solving, practical knowledge, confidence,
    overall — ship as data, and a company that assesses on something else adds
    it without a module.
    """
    _name = 'etp.interview.criterion'
    _description = 'Interview Evaluation Criterion'
    _order = 'sequence, id'

    name = fields.Char(required=True, translate=True)
    sequence = fields.Integer(default=10)
    code = fields.Char(help="Short key for referring to this criterion from data files.")
    description = fields.Char(translate=True)
    weight = fields.Float(
        default=1.0, required=True,
        help="Relative importance when the round combines criteria into a score.")
    max_score = fields.Float(default=10.0, required=True)
    active = fields.Boolean(default=True)

    _weight_positive = models.Constraint(
        'CHECK (weight > 0)', "A criterion's weight has to be above zero.")
    _max_score_positive = models.Constraint(
        'CHECK (max_score > 0)', "A criterion's maximum score has to be above zero.")
    _code_uniq = models.Constraint(
        'UNIQUE(code)', "Another criterion already uses that code.")
