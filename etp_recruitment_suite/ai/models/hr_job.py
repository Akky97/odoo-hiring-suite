"""What to look for in a CV for this particular role."""
from odoo import fields, models


class HrJob(models.Model):
    _inherit = 'hr.job'

    ai_enabled = fields.Boolean(compute='_compute_ai_enabled')
    ai_resume_prompt = fields.Text(
        string="Resume Screening Notes",
        help="What matters in a CV for this role, in your own words. The "
             "global prompt in Settings already tells the model how to score "
             "and what to return; this says what to weigh for this position.")

    def _compute_ai_enabled(self):
        enabled = self.env['etp.llm']._is_enabled()
        for job in self:
            job.ai_enabled = enabled
