from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .interview_schedule import DURATION_OPTIONS


class InterviewScheduleWizard(models.TransientModel):
    """Book a round for one or more candidates in a single pass.

    The candidate list is filtered to those actually eligible — sitting in the
    interview stage, not already booked for this round — because a scheduler
    offering the whole intake is a scheduler that books the wrong person.
    """
    _name = 'etp.interview.schedule.wizard'
    _description = 'Schedule Interviews'

    job_id = fields.Many2one('hr.job', string="Job Position", required=True)
    round_id = fields.Many2one(
        'hr.job.interview.round', string="Round", required=True,
        domain="[('job_id', '=', job_id)]")
    applicant_ids = fields.Many2many(
        'hr.applicant', string="Candidates",
        domain="[('id', 'in', eligible_applicant_ids)]")
    eligible_applicant_ids = fields.Many2many(
        'hr.applicant', 'etp_schedule_wizard_eligible_rel', 'wizard_id', 'applicant_id',
        compute='_compute_eligible_applicant_ids')
    eligible_count = fields.Integer(compute='_compute_eligible_applicant_ids')

    scheduled_start = fields.Datetime(
        string="Start", required=True, default=lambda self: fields.Datetime.now())
    duration_option = fields.Selection(
        DURATION_OPTIONS, string="Duration", default='30', required=True)
    duration_minutes = fields.Integer(
        string="Minutes", compute='_compute_duration_minutes', store=True, readonly=False)
    scheduled_end = fields.Datetime(compute='_compute_scheduled_end', string="Ends")

    interview_mode = fields.Selection(
        related='round_id.interview_mode', readonly=False, store=True)
    location = fields.Char()
    coordinator_id = fields.Many2one(
        'res.users', string="Coordinator", default=lambda self: self.env.user)
    interviewer_ids = fields.Many2many(
        'res.users', string="Interviewers",
        domain="[('id', 'in', available_interviewer_ids)]",
        help="Taken from the panel configured on the job position's round.")
    available_interviewer_ids = fields.Many2many(
        'res.users', 'etp_schedule_wizard_available_rel', 'wizard_id', 'user_id',
        compute='_compute_available_interviewers')

    @api.depends('job_id', 'round_id')
    def _compute_eligible_applicant_ids(self):
        """Candidates in the interview stage who have not sat this round yet."""
        for wizard in self:
            if not wizard.job_id:
                wizard.eligible_applicant_ids = False
                wizard.eligible_count = 0
                continue
            candidates = self.env['hr.applicant'].search([
                ('job_id', '=', wizard.job_id.id),
                ('active', '=', True),
                ('stage_id.is_interview_stage', '=', True),
            ])
            if wizard.round_id:
                booked = self.env['etp.interview.schedule'].search([
                    ('round_id', '=', wizard.round_id.id),
                    ('applicant_id', 'in', candidates.ids),
                    ('state', 'in', ('draft', 'scheduled', 'done')),
                ]).mapped('applicant_id')
                candidates -= booked
            wizard.eligible_applicant_ids = candidates
            wizard.eligible_count = len(candidates)

    @api.depends('round_id')
    def _compute_available_interviewers(self):
        for wizard in self:
            wizard.available_interviewer_ids = (
                wizard.round_id._all_interviewers() if wizard.round_id else False)

    @api.onchange('round_id')
    def _onchange_round_id(self):
        """Default the panel and the length from the round's configuration."""
        if not self.round_id:
            return
        self.interviewer_ids = self.round_id._all_interviewers()
        self.coordinator_id = self.round_id.coordinator_id or self.env.user
        minutes = self.round_id.duration_minutes or 30
        self.duration_option = (
            str(minutes) if str(minutes) in dict(DURATION_OPTIONS) else 'custom')
        self.duration_minutes = minutes

    @api.depends('duration_option')
    def _compute_duration_minutes(self):
        for wizard in self:
            if wizard.duration_option == 'custom':
                wizard.duration_minutes = wizard.duration_minutes or 30
            else:
                wizard.duration_minutes = int(wizard.duration_option or 30)

    @api.depends('scheduled_start', 'duration_minutes')
    def _compute_scheduled_end(self):
        for wizard in self:
            wizard.scheduled_end = (
                fields.Datetime.add(wizard.scheduled_start,
                                    minutes=wizard.duration_minutes or 30)
                if wizard.scheduled_start else False)

    def action_schedule(self):
        """Create one sitting per candidate, each with its own calendar event."""
        self.ensure_one()
        if not self.applicant_ids:
            raise UserError(_("Pick at least one candidate."))
        if not self.interviewer_ids:
            raise UserError(_("Assign at least one interviewer."))
        Schedule = self.env['etp.interview.schedule']
        created = Schedule
        for applicant in self.applicant_ids:
            schedule = Schedule.create({
                'applicant_id': applicant.id,
                'round_id': self.round_id.id,
                'coordinator_id': self.coordinator_id.id,
                'interviewer_ids': [fields.Command.set(self.interviewer_ids.ids)],
                'scheduled_start': self.scheduled_start,
                'duration_option': self.duration_option,
                'duration_minutes': self.duration_minutes,
                'interview_mode': self.interview_mode,
                'location': self.location or False,
            })
            # Books the calendar and, for a video round, mints the Meet link.
            schedule.action_schedule()
            schedule.action_create_evaluations()
            created |= schedule
        return {
            'type': 'ir.actions.act_window',
            'name': _("Scheduled Interviews"),
            'res_model': 'etp.interview.schedule',
            'view_mode': 'tree,form',
            'domain': [('id', 'in', created.ids)],
        }
