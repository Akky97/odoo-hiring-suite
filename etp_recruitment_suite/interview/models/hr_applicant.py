from odoo import _, api, fields, models


class HrApplicant(models.Model):
    """Interview access from the applicant, against stock recruitment."""
    _inherit = 'hr.applicant'

    interview_schedule_ids = fields.One2many(
        'etp.interview.schedule', 'applicant_id', string="Interviews")
    interview_count = fields.Integer(compute='_compute_interview_state')
    interview_done_count = fields.Integer(compute='_compute_interview_state')
    next_interview_date = fields.Datetime(compute='_compute_interview_state')

    @api.depends('interview_schedule_ids.state', 'interview_schedule_ids.scheduled_start')
    def _compute_interview_state(self):
        now = fields.Datetime.now()
        for applicant in self:
            schedules = applicant.interview_schedule_ids
            applicant.interview_count = len(schedules)
            applicant.interview_done_count = len(
                schedules.filtered(lambda s: s.state == 'done'))
            upcoming = schedules.filtered(
                lambda s: s.state == 'scheduled' and s.scheduled_start
                and s.scheduled_start >= now).sorted('scheduled_start')
            applicant.next_interview_date = upcoming[:1].scheduled_start or False

    def _next_recruitment_stage(self):
        """The column after this one, among those this position uses.

        Defined here as well as in the assessment module because either can be
        installed alone; both resolve to the same thing, so whichever loads
        second simply wins with identical behaviour.
        """
        self.ensure_one()
        stages = self.env['hr.recruitment.stage'].search([
            '|', ('job_ids', '=', False), ('job_ids', 'in', self.job_id.ids),
        ], order='sequence, id')
        return stages.filtered(
            lambda s: (s.sequence, s.id) > (self.stage_id.sequence, self.stage_id.id))[:1]

    def refuse_for_reason(self, reason, body=None):
        """Refuse exactly as the Refuse button does."""
        for applicant in self:
            if body:
                applicant.message_post(body=body)
            applicant.write({
                'refuse_reason_id': reason.id if reason else False,
                'active': False,
                'refuse_date': fields.Datetime.now(),
            })
        return True

    def action_schedule_interview(self):
        """Open the scheduler pre-filled for this candidate."""
        self.ensure_one()
        rounds = self.job_id.interview_round_ids.filtered('active').sorted(
            key=lambda r: (r.sequence, r.id))
        sat = self.interview_schedule_ids.filtered(
            lambda s: s.state in ('scheduled', 'done')).mapped('round_id')
        following = (rounds - sat)[:1] or rounds[:1]
        return {
            'type': 'ir.actions.act_window',
            'name': _("Schedule Interview"),
            'res_model': 'etp.interview.schedule.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_job_id': self.job_id.id,
                'default_round_id': following.id if following else False,
                'default_applicant_ids': [fields.Command.set(self.ids)],
            },
        }

    def action_open_interviews(self):
        """Past sittings and how they went."""
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _("Interviews — %(who)s", who=self.partner_name or ''),
            'res_model': 'etp.interview.schedule',
            'view_mode': 'tree,form',
            'domain': [('applicant_id', '=', self.id)],
            'context': {'default_applicant_id': self.id},
        }
