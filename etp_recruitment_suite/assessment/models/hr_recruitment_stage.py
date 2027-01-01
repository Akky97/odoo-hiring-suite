from odoo import fields, models


class HrRecruitmentStage(models.Model):
    """Marks which pipeline column means "sitting the assessment".

    A flag rather than hard-coding one record: a company that already has a
    column for this can point at theirs instead of using the one shipped here,
    and nothing downstream has to compare names.
    """
    _inherit = 'hr.recruitment.stage'

    is_assessment_stage = fields.Boolean(
        string="Assessment Stage",
        help="Entering this stage assigns the position's question paper and emails the "
             "candidate their link.")
