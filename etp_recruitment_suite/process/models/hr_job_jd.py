from odoo import _, api, fields, models
from odoo.exceptions import UserError

FORM_STEPS = [
    ('details', 'Position Details'),
    ('process', 'Description & Process'),
]

JD_STATES = [
    ('draft', 'Draft'),
    ('to_approve', 'Waiting Approval'),
    ('approved', 'Approved'),
    ('rejected', 'Rejected'),
]


class HrJob(models.Model):
    """The job description, its commercials, and who signs it off.

    Approval gates the rest of the setup: there is no point writing a question paper
    or booking a panel for a position whose scope and salary are still being
    argued over, so the question paper and the interview rounds stay locked until
    the named approver has agreed the description.
    """
    _inherit = 'hr.job'

    form_step = fields.Selection(
        FORM_STEPS, default='details', required=True, copy=False,
        help="Which half of the form is on screen. Both halves are the same "
             "record, so nothing is held unsaved while you move between them.")

    # --- the description itself ---
    responsibilities = fields.Html(
        string="Responsibilities", sanitize=True,
        help="What the person in this role is accountable for.")
    benefits = fields.Html(
        string="Benefits", sanitize=True,
        help="What the company offers — shown on the posting and in the offer.")

    # --- commercials ---
    currency_id = fields.Many2one(
        'res.currency', default=lambda self: self.env.company.currency_id.id, required=True)
    salary_min = fields.Monetary(string="Salary From", currency_field='currency_id')
    salary_max = fields.Monetary(string="Salary To", currency_field='currency_id')
    salary_range = fields.Char(compute='_compute_salary_range', string="Salary Range")
    recruitment_budget = fields.Monetary(
        string="Recruitment Budget", currency_field='currency_id',
        help="Budget for filling this position — agency fees, referral bonuses and the like.")

    # --- approval ---
    jd_state = fields.Selection(
        JD_STATES, string="JD Status", default='draft', required=True, index=True, tracking=True)
    jd_approver_id = fields.Many2one(
        'res.users', string="JD Approver", tracking=True,
        help="Signs off the description, salary range and budget before recruiting starts.")
    jd_submitted_by_id = fields.Many2one('res.users', string="Submitted By", readonly=True, copy=False)
    jd_submitted_on = fields.Datetime(readonly=True, copy=False)
    jd_approved_by_id = fields.Many2one('res.users', string="Approved By", readonly=True, copy=False)
    jd_approved_on = fields.Datetime(readonly=True, copy=False)
    jd_reject_reason = fields.Text(string="Rejection Reason", copy=False)
    jd_is_approved = fields.Boolean(compute='_compute_jd_is_approved', store=True)

    _salary_range_sane = models.Constraint(
        'CHECK (salary_max = 0 OR salary_min <= salary_max)',
        "The bottom of the salary range has to be at or below the top of it.",
    )

    @api.depends('jd_state')
    def _compute_jd_is_approved(self):
        for job in self:
            job.jd_is_approved = job.jd_state == 'approved'

    @api.depends('salary_min', 'salary_max', 'currency_id')
    def _compute_salary_range(self):
        for job in self:
            symbol = job.currency_id.symbol or ''
            if job.salary_min and job.salary_max:
                job.salary_range = '%s%s – %s%s' % (
                    symbol, f'{job.salary_min:,.0f}', symbol, f'{job.salary_max:,.0f}')
            elif job.salary_min:
                job.salary_range = _("from %(amount)s", amount=f'{symbol}{job.salary_min:,.0f}')
            elif job.salary_max:
                job.salary_range = _("up to %(amount)s", amount=f'{symbol}{job.salary_max:,.0f}')
            else:
                job.salary_range = _("Not set")

    # ------------------------------------------------------------------
    # Form steps
    # ------------------------------------------------------------------
    def action_step_process(self):
        """Settle the position, then write the description and the process."""
        for job in self:
            if not job.name:
                raise UserError(_("Give the position a name first."))
            job.form_step = 'process'
        return True

    def action_step_details(self):
        self.write({'form_step': 'details'})
        return True

    # ------------------------------------------------------------------
    # Approval
    # ------------------------------------------------------------------
    def action_jd_submit(self):
        for job in self:
            if not job.jd_approver_id:
                raise UserError(_(
                    "Name a JD approver for '%(job)s' before sending it for approval.",
                    job=job.name))
            missing = [label for label, value in (
                (_("job description"), job.description),
                (_("responsibilities"), job.responsibilities),
            ) if not value]
            if missing:
                raise UserError(_(
                    "Fill in the %(missing)s before sending this position for approval.",
                    missing=', '.join(missing)))
            job.write({
                'jd_state': 'to_approve',
                'jd_submitted_by_id': self.env.uid,
                'jd_submitted_on': fields.Datetime.now(),
                'jd_reject_reason': False,
            })
            job.activity_schedule(
                'mail.mail_activity_data_todo', user_id=job.jd_approver_id.id,
                summary=_("Approve the job description for %(job)s", job=job.name))
        return True

    def action_jd_approve(self):
        for job in self:
            job._assert_is_approver()
            job.write({
                'jd_state': 'approved',
                'jd_approved_by_id': self.env.uid,
                'jd_approved_on': fields.Datetime.now(),
            })
            job.activity_feedback(
                ['mail.mail_activity_data_todo'], user_id=job.jd_approver_id.id)
            job.message_post(body=_(
                "Job description approved. The question paper and interview rounds can now be set up."))
        return True

    def action_jd_reject(self):
        for job in self:
            job._assert_is_approver()
            if not (job.jd_reject_reason or '').strip():
                raise UserError(_(
                    "Say what needs changing — the reason goes back to whoever wrote the JD."))
            job.write({'jd_state': 'rejected'})
            job.message_post(body=_(
                "Job description rejected.<br/>Reason: %(reason)s", reason=job.jd_reject_reason))
        return True

    def action_jd_reset(self):
        self.write({'jd_state': 'draft'})
        return True

    # ------------------------------------------------------------------
    # Publishing
    # ------------------------------------------------------------------
    def action_jd_publish(self):
        """Put the approved position on the careers site.

        Gated on approval rather than left to the generic website toggle: a
        position whose scope and salary are still being argued over should not
        be collecting applications, and the website button alone would happily
        publish a draft.
        """
        for job in self:
            job._assert_jd_approved(_("the position"))
            vals = {'is_published': True}
            if 'published_date' in job._fields and not job.published_date:
                vals['published_date'] = fields.Datetime.now()
            job.write(vals)
            job.message_post(body=_(
                "Position published. Candidates can now apply."))
        return True

    def action_jd_unpublish(self):
        """Take it back off the site, without touching the approval."""
        for job in self:
            job.write({'is_published': False})
            job.message_post(body=_(
                "Position unpublished. It is no longer open to applications."))
        return True

    def _assert_is_approver(self):
        self.ensure_one()
        if self.env.user == self.jd_approver_id:
            return
        if self.env.user.has_group('hr_recruitment.group_hr_recruitment_manager'):
            return
        raise UserError(_(
            "'%(job)s' is for %(who)s to approve.",
            job=self.name, who=self.jd_approver_id.name or _("its named approver")))

    def _assert_jd_approved(self, what):
        """Guard the setup steps that only make sense on an agreed position."""
        self.ensure_one()
        if self.jd_state != 'approved':
            raise UserError(_(
                "The job description for '%(job)s' is not approved yet, so %(what)s cannot be set "
                "up. Get the JD signed off first.", job=self.name, what=what))

    def action_open_assessment_paper(self):
        self._assert_jd_approved(_("the question paper"))
        return super().action_open_assessment_paper()
