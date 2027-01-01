from odoo import _, api, fields, models
from odoo.exceptions import UserError


class TelephonicRoundWizard(models.TransientModel):
    """What the screener learned on the call, and the pass/fail that follows.

    A wizard rather than fields on the applicant because the call is an event:
    it happened once, at a time, and the numbers it produced — expected salary,
    notice period, years of experience — are what the recruiter needs captured
    before they forget. Writing them onto the applicant as well means later
    screens can filter on them.
    """
    _name = 'etp.telephonic.round.wizard'
    _description = 'Telephonic Round Screening'

    applicant_id = fields.Many2one(
        'hr.applicant', required=True, ondelete='cascade', readonly=True)
    progress_id = fields.Many2one(
        'hr.applicant.stage.progress', required=True, ondelete='cascade', readonly=True)
    job_id = fields.Many2one(related='applicant_id.job_id', readonly=True)
    partner_name = fields.Char(related='applicant_id.partner_name', readonly=True)

    call_date = fields.Datetime(
        string="Call Date", required=True, default=lambda self: fields.Datetime.now())
    years_experience = fields.Float(string="Years of Experience")
    relevant_experience = fields.Float(string="Relevant Experience (Years)")
    current_ctc = fields.Monetary(string="Current CTC", currency_field='currency_id')
    expected_ctc = fields.Monetary(string="Expected CTC", currency_field='currency_id')
    notice_period_days = fields.Integer(string="Notice Period (Days)")
    current_location = fields.Char()
    willing_to_relocate = fields.Boolean()
    currency_id = fields.Many2one(
        'res.currency', default=lambda self: self.env.company.currency_id.id, required=True)

    # Shown so the screener can see at once whether the ask is affordable.
    salary_range = fields.Char(related='job_id.salary_range', string="Budgeted Range", readonly=True)
    above_budget = fields.Boolean(compute='_compute_above_budget')

    notes = fields.Text(string="Call Notes")
    other_details = fields.Text()

    candidate_email = fields.Char(related='applicant_id.email_from', readonly=True)

    # Whether passing also triggers something — set by whichever engine module
    # handles the step that follows. The base wizard stays ignorant of them:
    # a telephonic call is a telephonic call whether or not assessments are
    # installed.
    next_step_summary = fields.Char(
        compute='_compute_next_step_summary',
        help="What passing this round sets in motion.")

    @api.depends('expected_ctc', 'job_id.salary_max')
    def _compute_above_budget(self):
        for wizard in self:
            ceiling = wizard.job_id.salary_max
            wizard.above_budget = bool(ceiling and wizard.expected_ctc > ceiling)

    def _next_progress(self):
        """The step a pass would open, whatever its type."""
        self.ensure_one()
        return self.applicant_id.stage_progress_ids.filtered(
            lambda p: (p.sequence, p.id) > (self.progress_id.sequence, self.progress_id.id)
        ).sorted(key=lambda p: (p.sequence, p.id))[:1]

    @api.depends('applicant_id', 'progress_id')
    def _compute_next_step_summary(self):
        for wizard in self:
            following = wizard._next_progress()
            wizard.next_step_summary = (
                following.selection_stage_id.name if following
                else _("Nothing — this is the last step"))

    def _record_call(self):
        """Keep the call on the applicant's chatter and the stage's remarks."""
        self.ensure_one()
        currency = self.currency_id.symbol or ''
        lines = [
            (_("Experience"), _("%(total)s yrs (%(relevant)s relevant)",
                                total=self.years_experience, relevant=self.relevant_experience)),
            (_("Current CTC"), f'{currency}{self.current_ctc:,.0f}' if self.current_ctc else '—'),
            (_("Expected CTC"), f'{currency}{self.expected_ctc:,.0f}' if self.expected_ctc else '—'),
            (_("Notice period"), _("%(days)s days", days=self.notice_period_days)),
            (_("Location"), self.current_location or '—'),
            (_("Relocate"), _("Yes") if self.willing_to_relocate else _("No")),
        ]
        rows = ''.join(
            f'<tr><td style="padding-right:12px;color:#777;">{label}</td>'
            f'<td>{value}</td></tr>' for label, value in lines)
        body = _("<b>Telephonic round</b> on %(when)s<table>%(rows)s</table>",
                 when=self.call_date, rows=rows)
        if self.notes:
            body += _("<p><b>Notes:</b> %(notes)s</p>", notes=self.notes)
        if self.other_details:
            body += _("<p>%(details)s</p>", details=self.other_details)
        self.applicant_id.message_post(body=body)

        remarks = [_("Telephonic round on %(when)s.", when=self.call_date)]
        if self.notes:
            remarks.append(self.notes)
        self.progress_id.remarks = '\n'.join(remarks)

        # Carried onto the applicant so later screens can filter on them.
        applicant_vals = {}
        if 'salary_expected' in self.applicant_id._fields and self.expected_ctc:
            applicant_vals['salary_expected'] = self.expected_ctc
        if 'salary_proposed' in self.applicant_id._fields and self.current_ctc:
            applicant_vals['salary_proposed'] = self.current_ctc
        if applicant_vals:
            self.applicant_id.write(applicant_vals)

    def _before_pass(self):
        """Hook for engine modules to refuse a pass they cannot follow through."""
        return True

    def _after_pass(self):
        """Hook for engine modules to act once the step is cleared.

        Returns an action to show the user, or None. Called after action_clear,
        which is what opens the next step — so by now whatever that step creates
        exists and can be acted on rather than guessed at.
        """
        return None

    def action_pass(self):
        self.ensure_one()
        self._before_pass()
        self._record_call()
        self.progress_id.action_clear()
        return self._after_pass() or {'type': 'ir.actions.act_window_close'}

    def action_fail(self):
        self.ensure_one()
        if not (self.notes or '').strip():
            raise UserError(_(
                "Write a note saying why the call did not go forward — it is the only record "
                "of the decision."))
        self._record_call()
        self.progress_id.action_fail()
        return {'type': 'ir.actions.act_window_close'}
