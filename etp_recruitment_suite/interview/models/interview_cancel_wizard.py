from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .interview_schedule import DURATION_OPTIONS

CANCEL_MODES = [
    ('reschedule', 'Reschedule — new time, new meeting link'),
    ('decide', 'Call it off and decide the candidate now'),
]

DECISIONS = [
    ('pass', 'Pass — move to the next stage without this round'),
    ('reject', 'Reject — refuse the application'),
]


class InterviewCancelWizard(models.TransientModel):
    """Calling off a booked interview, and what happens to the candidate.

    Two different things get called "cancel" in practice: the slot is wrong and
    needs moving, or the interview is not happening at all and someone has
    already made up their mind. They need different follow-through — one rebooks,
    the other settles the application — so the wizard asks which it is rather
    than guessing.

    Either way a reason is required: a cancelled interview with no explanation is
    the thing nobody can account for three weeks later.
    """
    _name = 'etp.interview.cancel.wizard'
    _description = 'Cancel or Reschedule an Interview'

    schedule_id = fields.Many2one(
        'etp.interview.schedule', required=True, ondelete='cascade', readonly=True)
    applicant_id = fields.Many2one(related='schedule_id.applicant_id', readonly=True)
    round_id = fields.Many2one(related='schedule_id.round_id', readonly=True)
    job_id = fields.Many2one(related='schedule_id.job_id', readonly=True)
    current_start = fields.Datetime(related='schedule_id.scheduled_start', readonly=True)
    current_link = fields.Char(related='schedule_id.meeting_link', readonly=True)
    interview_mode = fields.Selection(related='schedule_id.interview_mode', readonly=True)

    mode = fields.Selection(CANCEL_MODES, required=True, default='reschedule')
    # Not required on the field: a NOT NULL column stops the dialog opening at
    # all, so there is nowhere to type the reason into. The view marks it
    # required and action_apply enforces it, which also covers API callers.
    reason = fields.Text(help="Goes on the applicant's chatter and the record.")

    # --- reschedule ---
    new_start = fields.Datetime(string="New Start")
    duration_option = fields.Selection(DURATION_OPTIONS, string="Duration", default='30')
    duration_minutes = fields.Integer(
        string="Minutes", compute='_compute_duration_minutes', store=True, readonly=False)
    new_end = fields.Datetime(compute='_compute_new_end', string="New End")
    notify_candidate = fields.Boolean(
        default=True, help="Post the new time to the applicant's chatter.")

    # --- decide ---
    decision = fields.Selection(DECISIONS, string="Decision")
    has_next_round = fields.Boolean(compute='_compute_has_next_round')

    @api.depends('duration_option')
    def _compute_duration_minutes(self):
        for wizard in self:
            if wizard.duration_option == 'custom':
                wizard.duration_minutes = wizard.duration_minutes or 30
            else:
                wizard.duration_minutes = int(wizard.duration_option or 30)

    @api.depends('new_start', 'duration_minutes')
    def _compute_new_end(self):
        for wizard in self:
            wizard.new_end = (
                fields.Datetime.add(wizard.new_start, minutes=wizard.duration_minutes or 30)
                if wizard.new_start else False)

    @api.depends('schedule_id')
    def _compute_has_next_round(self):
        for wizard in self:
            wizard.has_next_round = bool(wizard.schedule_id.round_id._next_round())

    @api.onchange('schedule_id')
    def _onchange_schedule_id(self):
        """Start from the booking's own length, so a reschedule keeps it."""
        schedule = self.schedule_id
        if not schedule:
            return
        self.duration_option = schedule.duration_option
        self.duration_minutes = schedule.duration_minutes

    def action_apply(self):
        self.ensure_one()
        if not (self.reason or '').strip():
            raise UserError(_("Say why the interview is being called off."))
        if self.mode == 'reschedule':
            if not self.new_start:
                raise UserError(_("Pick the new date and time."))
            if self.new_start <= fields.Datetime.now():
                raise UserError(_("The new slot is in the past."))
            self.schedule_id._reschedule_with_new_meeting(
                self.new_start, self.duration_option, self.duration_minutes,
                self.reason, notify=self.notify_candidate)
            return {
                'type': 'ir.actions.act_window',
                'res_model': 'etp.interview.schedule',
                'res_id': self.schedule_id.id,
                'view_mode': 'form',
            }
        if not self.decision:
            raise UserError(_("Say what happens to the candidate — pass or reject."))
        self.schedule_id._cancel_and_decide(self.reason, self.decision)
        return {'type': 'ir.actions.act_window_close'}
