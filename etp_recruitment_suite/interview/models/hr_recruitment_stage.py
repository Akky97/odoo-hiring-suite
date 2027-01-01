from odoo import fields, models


class HrRecruitmentStage(models.Model):
    """Marks which pipeline column means "being interviewed"."""
    _inherit = 'hr.recruitment.stage'

    is_interview_stage = fields.Boolean(
        string="Interview Stage",
        help="Candidates in this stage are the ones offered up for scheduling.")
