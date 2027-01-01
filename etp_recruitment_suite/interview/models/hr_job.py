from odoo import api, fields, models


class HrJob(models.Model):
    _inherit = 'hr.job'

    interview_round_ids = fields.One2many(
        'hr.job.interview.round', 'job_id', string="Interview Rounds", copy=True)
    interview_round_count = fields.Integer(compute='_compute_interview_round_count')

    @api.depends('interview_round_ids')
    def _compute_interview_round_count(self):
        for job in self:
            job.interview_round_count = len(job.interview_round_ids)
