from odoo import _, api, fields, models
from odoo.exceptions import UserError

SCHEDULE_STATES = [
    ('draft', 'To Schedule'),
    ('scheduled', 'Scheduled'),
    ('done', 'Completed'),
    ('cancelled', 'Cancelled'),
]

DURATION_OPTIONS = [
    ('15', '15 minutes'),
    ('30', '30 minutes'),
    ('45', '45 minutes'),
    ('60', '1 hour'),
    ('custom', 'Custom'),
]

# What the panel decides to do with the candidate, as opposed to how they
# scored: a strong candidate can still need another round.
DECISIONS_LABEL = {
    'pass': 'Passed without sitting the round',
    'reject': 'Rejected',
}

OUTCOMES = [
    ('pass', 'Pass — move to the next stage'),
    ('next_round', 'Schedule another round'),
    ('fail', 'Fail — refuse the application'),
]

RECOMMENDATIONS = [
    ('strongly_recommended', 'Strongly Recommended'),
    ('recommended', 'Recommended'),
    ('on_hold', 'On Hold'),
    ('not_recommended', 'Not Recommended'),
]


class InterviewSchedule(models.Model):
    """One sitting of one round for one candidate.

    Scheduling goes through calendar.event rather than a private datetime
    field, so the interview shows up in everyone's calendar, invitations work,
    and a video round picks up a Meet link from the Google Meet module without
    this model knowing anything about Google.
    """
    _name = 'etp.interview.schedule'
    _description = 'Interview Schedule'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'scheduled_start desc, id desc'
    _rec_name = 'display_name'

    applicant_id = fields.Many2one(
        'hr.applicant', required=True, ondelete='cascade', index=True, tracking=True)
    round_id = fields.Many2one(
        'hr.job.interview.round', string="Round", required=True, ondelete='restrict', index=True)
    job_id = fields.Many2one(related='applicant_id.job_id', store=True, index=True)
    company_id = fields.Many2one(related='applicant_id.company_id', store=True, index=True)

    interview_type = fields.Selection(related='round_id.interview_type', store=True)
    interview_mode = fields.Selection(
        related='round_id.interview_mode', store=True, readonly=False,
        help="Taken from the round, and overridable for a single sitting.")
    coordinator_id = fields.Many2one(
        'res.users', string="Coordinator",
        default=lambda self: self.env.user, tracking=True)
    interviewer_ids = fields.Many2many(
        'res.users', 'etp_interview_schedule_user_rel', 'schedule_id', 'user_id',
        string="Interviewers", tracking=True)

    scheduled_start = fields.Datetime(tracking=True)
    duration_option = fields.Selection(
        DURATION_OPTIONS, string="Duration", default='30', required=True,
        help="Pick a length, or Custom to type the minutes.")
    duration_minutes = fields.Integer(
        string="Minutes", compute='_compute_duration_minutes', store=True, readonly=False)
    scheduled_end = fields.Datetime(
        compute='_compute_scheduled_end', store=True,
        help="Derived from the start and the duration — nobody types it twice.")
    location = fields.Char(help="Room or address for a face-to-face sitting.")
    meeting_link = fields.Char(
        compute='_compute_meeting_link', store=True,
        help="Filled from the calendar event for a video round.")
    calendar_event_id = fields.Many2one(
        'calendar.event', string="Calendar Event", ondelete='set null', copy=False, readonly=True)

    state = fields.Selection(
        SCHEDULE_STATES, default='draft', required=True, index=True, tracking=True)
    reschedule_count = fields.Integer(readonly=True, default=0)
    cancel_reason = fields.Text()

    evaluation_ids = fields.One2many(
        'etp.interview.evaluation', 'schedule_id', string="Evaluations")
    evaluation_count = fields.Integer(compute='_compute_evaluation_state', store=True)
    pending_evaluation_count = fields.Integer(compute='_compute_evaluation_state', store=True)
    round_score = fields.Float(compute='_compute_evaluation_state', store=True)
    final_recommendation = fields.Selection(
        RECOMMENDATIONS, tracking=True,
        help="The recruitment manager's call for the round, across all evaluations.")
    outcome = fields.Selection(
        OUTCOMES, string="Outcome", tracking=True,
        help="What happens to the candidate after this round.")
    decision_remarks = fields.Text()
    is_due = fields.Boolean(
        compute='_compute_is_due', search='_search_is_due',
        help="The sitting has finished, so feedback is now owed.")

    @api.depends('applicant_id.partner_name', 'round_id.name')
    def _compute_display_name(self):
        for schedule in self:
            schedule.display_name = '%s — %s' % (
                schedule.applicant_id.partner_name or '', schedule.round_id.name or '')

    @api.depends('duration_option', 'round_id.duration_minutes')
    def _compute_duration_minutes(self):
        for schedule in self:
            if schedule.duration_option == 'custom':
                schedule.duration_minutes = (
                    schedule.duration_minutes or schedule.round_id.duration_minutes or 30)
            else:
                schedule.duration_minutes = int(schedule.duration_option or 30)

    @api.depends('scheduled_start', 'duration_minutes')
    def _compute_scheduled_end(self):
        for schedule in self:
            schedule.scheduled_end = (
                fields.Datetime.add(schedule.scheduled_start,
                                    minutes=schedule.duration_minutes or 30)
                if schedule.scheduled_start else False)

    @api.depends('scheduled_end', 'state')
    def _compute_is_due(self):
        now = fields.Datetime.now()
        for schedule in self:
            schedule.is_due = bool(
                schedule.state == 'scheduled' and schedule.scheduled_end
                and schedule.scheduled_end <= now)

    def _search_is_due(self, operator, value):
        """Makes the Feedback Due filter work on an unstored field.

        Storing it would mean a cron to flip the flag as each interview ends;
        a search method compares against the clock at query time instead, which
        is always right and costs nothing to maintain.
        """
        if operator not in ('=', '!='):
            raise NotImplementedError(operator)
        due = bool(value) == (operator == '=')
        now = fields.Datetime.now()
        condition = [('state', '=', 'scheduled'), ('scheduled_end', '<=', now)]
        if due:
            return condition
        return ['!', '&'] + condition

    @api.depends('calendar_event_id.videocall_location')
    def _compute_meeting_link(self):
        """Prefer a Google Meet link when that module is installed, else
        whatever meeting URL the calendar event carries."""
        has_meet = 'google_meet_url' in self.env['calendar.event']._fields
        for schedule in self:
            event = schedule.calendar_event_id
            if not event:
                schedule.meeting_link = False
                continue
            schedule.meeting_link = (
                (has_meet and event.google_meet_url) or event.videocall_location or False)

    @api.depends('evaluation_ids.state', 'evaluation_ids.weighted_score',
                 'interviewer_ids', 'round_id.score_method')
    def _compute_evaluation_state(self):
        for schedule in self:
            evaluations = schedule.evaluation_ids
            submitted = evaluations.filtered(lambda e: e.state == 'submitted')
            schedule.evaluation_count = len(submitted)
            # Every interviewer owes an evaluation; the round is not done until
            # they have all filed one.
            schedule.pending_evaluation_count = max(
                0, len(schedule.interviewer_ids) - len(submitted))
            scores = submitted.mapped('weighted_score')
            if not scores:
                schedule.round_score = 0.0
            elif schedule.round_id.score_method == 'lowest':
                schedule.round_score = min(scores)
            elif schedule.round_id.score_method == 'manual':
                # The manager decides; the average is shown for reference only.
                schedule.round_score = sum(scores) / len(scores)
            else:
                schedule.round_score = sum(scores) / len(scores)

    # ------------------------------------------------------------------
    # Scheduling
    # ------------------------------------------------------------------
    def action_schedule(self):
        for schedule in self:
            if not schedule.scheduled_start:
                raise UserError(_("Pick a date and time for the interview first."))
            if not schedule.interviewer_ids:
                raise UserError(_("Assign at least one interviewer."))
            schedule._sync_calendar_event()
            schedule.state = 'scheduled'
            schedule.message_post(body=_(
                "Interview scheduled for %(when)s.", when=schedule.scheduled_start))
            for interviewer in schedule.interviewer_ids:
                schedule.activity_schedule(
                    'mail.mail_activity_data_meeting', user_id=interviewer.id,
                    date_deadline=schedule.scheduled_start.date(),
                    summary=_("Interview: %(who)s", who=schedule.applicant_id.partner_name))
        return True

    def _sync_calendar_event(self):
        """Create or move the calendar event behind this sitting."""
        self.ensure_one()
        stop = self.scheduled_end or fields.Datetime.add(
            self.scheduled_start, minutes=self.duration_minutes or 30)
        partners = self.interviewer_ids.mapped('partner_id')
        if self.applicant_id.partner_id:
            partners |= self.applicant_id.partner_id
        vals = {
            'name': _("Interview: %(who)s — %(round)s",
                      who=self.applicant_id.partner_name or '',
                      round=self.round_id.name or ''),
            'start': self.scheduled_start,
            'stop': stop,
            'duration': (self.duration_minutes or 30) / 60.0,
            'partner_ids': [fields.Command.set(partners.ids)],
            'location': self.location or False,
            'description': self.round_id.instructions or False,
        }
        # Asking for a Meet link is optional: the field only exists when the
        # Google Meet module is installed, and a video round without it just
        # carries whatever meeting URL the calendar event already has.
        if 'is_google_meet' in self.env['calendar.event']._fields:
            vals['is_google_meet'] = self.interview_mode == 'video'
        if self.calendar_event_id:
            self.calendar_event_id.write(vals)
        else:
            self.calendar_event_id = self.env['calendar.event'].create(vals)

    def action_open_cancel_wizard(self):
        """Calling off a booking: move it, or decide the candidate."""
        self.ensure_one()
        if self.state not in ('draft', 'scheduled'):
            raise UserError(_(
                "This interview is already %(state)s.",
                state=dict(SCHEDULE_STATES).get(self.state)))
        return {
            'type': 'ir.actions.act_window',
            'name': _("Cancel Interview"),
            'res_model': 'etp.interview.cancel.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_schedule_id': self.id},
        }

    def _drop_meeting(self):
        """Remove the calendar event, and with it the Google Meet.

        Deleting the event is what cancels the Meet — calendar.event.unlink in
        the Google module deletes the Google-side event, which takes the
        conference with it. Clearing the link fields here would leave a live
        meeting nobody is watching.
        """
        for schedule in self:
            if schedule.calendar_event_id:
                schedule.calendar_event_id.unlink()
            schedule.calendar_event_id = False

    def _reschedule_with_new_meeting(self, new_start, duration_option, duration_minutes,
                                     reason, notify=True):
        """Move the interview and issue a fresh meeting link.

        The old Meet is cancelled rather than reused: a candidate who kept the
        first link in their calendar must not be able to walk into a room the
        panel has left, and a reused link makes the old invitation look valid.
        """
        self.ensure_one()
        previous_start = self.scheduled_start
        self._drop_meeting()
        self.write({
            'scheduled_start': new_start,
            'duration_option': duration_option,
            'duration_minutes': duration_minutes,
            'reschedule_count': self.reschedule_count + 1,
            'cancel_reason': reason,
            'state': 'draft',
        })
        # Books a new event, and for a video round mints a new Meet link.
        self.action_schedule()
        body = _(
            "Interview moved from <b>%(was)s</b> to <b>%(now)s</b>.<br/>Reason: %(reason)s",
            was=previous_start or _("unscheduled"), now=new_start, reason=reason)
        if self.meeting_link:
            body += _("<br/>A new meeting link has been issued; the previous one no longer works.")
        self.message_post(body=body)
        if notify:
            self.applicant_id.message_post(body=body)
        return True

    def _cancel_and_decide(self, reason, decision):
        """Call the interview off and settle the candidate in one step.

        Used when the interview is not going to happen and somebody has already
        made up their mind — a referral waved through, or a candidate withdrawn.
        The outcome is recorded on the sitting so the decision is traceable to
        the round it replaced, not just to a cancelled booking.
        """
        self.ensure_one()
        self._drop_meeting()
        self.write({
            'state': 'cancelled',
            'cancel_reason': reason,
            'outcome': 'pass' if decision == 'pass' else 'fail',
        })
        self.message_post(body=_(
            "Interview cancelled and decided without sitting it: <b>%(decision)s</b>."
            "<br/>Reason: %(reason)s",
            decision=dict(DECISIONS_LABEL).get(decision, decision), reason=reason))
        # Same follow-through as a completed round, so the candidate moves the
        # same way whether the panel met them or not.
        self._apply_outcome()
        self._on_round_completed()
        return True

    def action_open_evaluations(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _("Evaluations"),
            'res_model': 'etp.interview.evaluation',
            'view_mode': 'list,form',
            'domain': [('schedule_id', '=', self.id)],
            'context': {'default_schedule_id': self.id},
        }

    def action_create_evaluations(self):
        """Give each interviewer their own evaluation to fill in.

        One per interviewer rather than one shared form: the brief asks for each
        interviewer's view stored separately, and a shared form would quietly
        let the last one to save overwrite the others.
        """
        for schedule in self:
            existing = schedule.evaluation_ids.mapped('interviewer_id')
            for interviewer in schedule.interviewer_ids - existing:
                self.env['etp.interview.evaluation'].create({
                    'schedule_id': schedule.id,
                    'interviewer_id': interviewer.id,
                })
        return True

    # ------------------------------------------------------------------
    # Outcome
    # ------------------------------------------------------------------
    def action_complete(self):
        """Record the panel's decision and act on it.

        The outcome is a separate choice from the score because a strong
        candidate can still need another round, and a weak one can be worth
        keeping warm. Defaulted from the score so the common case is one click.
        """
        for schedule in self:
            if schedule.pending_evaluation_count:
                raise UserError(_(
                    "%(n)s interviewers have not filed an evaluation yet.",
                    n=schedule.pending_evaluation_count))
            if not schedule.final_recommendation:
                raise UserError(_(
                    "Record the final recommendation for this round before completing it."))
            if not schedule.outcome:
                raise UserError(_(
                    "Say what happens next — pass, another round, or refuse."))
            schedule.state = 'done'
            schedule._apply_outcome()
            schedule._on_round_completed()
            schedule.message_post(body=_(
                "Round completed: <b>%(rec)s</b> at %(score).1f — %(outcome)s.",
                rec=dict(RECOMMENDATIONS).get(schedule.final_recommendation),
                score=schedule.round_score,
                outcome=dict(OUTCOMES).get(schedule.outcome)))
        return True

    @api.onchange('final_recommendation')
    def _onchange_final_recommendation(self):
        """Suggest the obvious outcome; the panel can still override it."""
        if not self.final_recommendation:
            return
        self.outcome = {
            'strongly_recommended': 'pass',
            'recommended': 'pass',
            'on_hold': 'next_round',
            'not_recommended': 'fail',
        }.get(self.final_recommendation)

    def _apply_outcome(self):
        """Move the candidate through Odoo's own recruitment pipeline.

        Skipped when something else is driving the applicant — a selection
        process above this module would otherwise move them twice.
        """
        from .res_config_settings import (
            PARAM_AUTO_ADVANCE, PARAM_AUTO_REFUSE, PARAM_REFUSE_REASON, get_bool_param)
        for schedule in self:
            if schedule._is_externally_driven():
                continue
            applicant = schedule.applicant_id
            if schedule.outcome == 'pass' and get_bool_param(self.env, PARAM_AUTO_ADVANCE):
                following = applicant._next_recruitment_stage()
                if following:
                    applicant.stage_id = following
                    applicant.message_post(body=_(
                        "Passed <b>%(round)s</b>. Moved to <b>%(stage)s</b>.",
                        round=schedule.round_id.name, stage=following.name))
            elif schedule.outcome == 'fail' and get_bool_param(self.env, PARAM_AUTO_REFUSE):
                reason_id = self.env['ir.config_parameter'].sudo().get_param(PARAM_REFUSE_REASON)
                reason = (self.env['hr.applicant.refuse.reason'].browse(int(reason_id)).exists()
                          if reason_id else self.env.ref(
                              'etp_recruitment_suite.refuse_reason_interview',
                              raise_if_not_found=False))
                applicant.refuse_for_reason(reason, body=_(
                    "Did not pass <b>%(round)s</b>.", round=schedule.round_id.name))
            # 'next_round' leaves the candidate where they are: the interview
            # stage is exactly where someone waiting for another round belongs.
        return True

    def round_passed(self):
        """Whether this sitting cleared its round, by the round's own rule."""
        self.ensure_one()
        round_ = self.round_id
        if round_.passing_criteria == 'score':
            return self.round_score >= round_.min_passing_score
        if round_.passing_criteria == 'recommendation':
            return self.final_recommendation in ('strongly_recommended', 'recommended')
        return self.final_recommendation != 'not_recommended'

    def _is_externally_driven(self):
        """Whether something else decides where this candidate goes next."""
        self.ensure_one()
        return False

    def _on_round_completed(self):
        """The sitting is finished and has a verdict.

        A no-op here; a module running its own selection process overrides it.
        """
        return True

    def action_schedule_next_round(self):
        """Open the scheduler for whatever round comes after this one."""
        self.ensure_one()
        following = self.round_id._next_round()
        if not following:
            raise UserError(_(
                "'%(round)s' is the last round configured for %(job)s.",
                round=self.round_id.name, job=self.job_id.name))
        return {
            'type': 'ir.actions.act_window',
            'name': _("Schedule %(round)s", round=following.name),
            'res_model': 'etp.interview.schedule.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_job_id': self.job_id.id,
                'default_round_id': following.id,
                'default_applicant_ids': [fields.Command.set(self.applicant_id.ids)],
            },
        }
