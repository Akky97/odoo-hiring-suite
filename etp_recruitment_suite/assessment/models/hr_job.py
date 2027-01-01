from odoo import fields, models


class HrJob(models.Model):
    """The question paper this position's candidates sit."""
    _inherit = 'hr.job'

    assessment_template_id = fields.Many2one(
        'etp.assessment.template', string="Question Paper",
        domain="[('state', '=', 'published')]",
        help="Assigned automatically when a candidate reaches the assessment stage. "
             "Leave empty if this position has no written test.")
