from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from .assessment_question_bank import OBJECTIVE_TYPES
from .assessment_template import ASSIGNABLE_STATES
from .res_config_settings import (
    PARAM_AUTO_ADVANCE, PARAM_AUTO_REFUSE, PARAM_REFUSE_REASON, get_bool_param)

RESULT_STATES = [
    ('pending', 'Pending'),
    ('in_progress', 'In Progress'),
    ('passed', 'Passed'),
    ('failed', 'Failed'),
    ('reassessment', 'Reassessment Required'),
]

INTEGRITY_VERDICTS = [
    ('clean', 'Clean'),
    ('flagged', 'Flagged'),
    ('void', 'Void'),
]

INCIDENT_TYPES = [
    ('absent', 'Candidate Absent from Screen'),
    ('other_person', 'Second Person Present'),
    ('external_help', 'External Help Suspected'),
    ('device_misuse', 'Device or Material Misuse'),
    ('tab_switch', 'Left the Test Window'),
    ('other', 'Other'),
]


class Assessment(models.Model):
    """One candidate's attempt at one question paper.

    Scoring splits in two. The objective part is arithmetic and runs on submit.
    The subjective part waits for a person, and until every subjective answer
    carries a mark the result stays at In Progress rather than reporting a
    partial score as if it were final.
    """
    _name = 'etp.assessment'
    _description = 'Candidate Assessment'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'create_date desc, id desc'
    _rec_name = 'display_name'

    applicant_id = fields.Many2one(
        'hr.applicant', required=True, ondelete='cascade', index=True, tracking=True)
    template_id = fields.Many2one(
        'etp.assessment.template', string="Question Paper", required=True,
        ondelete='restrict', index=True)
    job_id = fields.Many2one(related='applicant_id.job_id', store=True, index=True)
    company_id = fields.Many2one(related='applicant_id.company_id', store=True, index=True)

    attempt_number = fields.Integer(default=1, readonly=True)
    poc_user_id = fields.Many2one(
        'res.users', string="Assessment POC", tracking=True,
        help="Marks the subjective answers and rules on attempt integrity.")

    answer_ids = fields.One2many('etp.assessment.answer', 'assessment_id', string="Answers")
    warning_ids = fields.One2many('etp.assessment.warning', 'assessment_id', string="Incidents")
    warning_count = fields.Integer(compute='_compute_warning_count', store=True)

    started_on = fields.Datetime(readonly=True, copy=False)
    submitted_on = fields.Datetime(readonly=True, copy=False)
    duration_minutes = fields.Integer(related='template_id.duration_minutes')
    deadline = fields.Datetime(compute='_compute_deadline', store=True)

    total_marks = fields.Float(compute='_compute_scores', store=True)
    obtained_marks = fields.Float(compute='_compute_scores', store=True)
    percentage = fields.Float(compute='_compute_scores', store=True)
    objective_marks = fields.Float(compute='_compute_scores', store=True)
    subjective_marks = fields.Float(compute='_compute_scores', store=True)
    pending_evaluation_count = fields.Integer(compute='_compute_scores', store=True)

    evaluation_type = fields.Selection(
        related='template_id.assessment_type', store=True, string="Evaluation Type")
    result_state = fields.Selection(
        RESULT_STATES, default='pending', required=True, index=True, tracking=True,
        string="Result")
    evaluated_by_id = fields.Many2one('res.users', string="Evaluated By", readonly=True)
    evaluated_on = fields.Datetime(readonly=True)
    poc_remarks = fields.Text(string="POC Remarks")

    # Manual invigilation stands in for the vision-based proctoring that was
    # stripped out. A verdict is required before a result is published, so an
    # attempt nobody vouched for cannot quietly become a pass.
    integrity_verdict = fields.Selection(
        INTEGRITY_VERDICTS, string="Integrity", tracking=True,
        help="Recorded by the invigilator before the result is published.")
    integrity_remarks = fields.Text(
        help="Required when an attempt is flagged or voided.")
    invigilator_id = fields.Many2one('res.users', string="Invigilator")

    is_locked = fields.Boolean(
        compute='_compute_is_locked', store=True,
        help="Submitted attempts are closed to further answers.")

    _unique_attempt = models.Constraint(
        'UNIQUE(applicant_id, template_id, attempt_number)',
        "This candidate already has an attempt with that number for this paper.",
    )

    @api.depends('applicant_id.partner_name', 'template_id.name', 'attempt_number')
    def _compute_display_name(self):
        for assessment in self:
            suffix = (_(" (attempt %(n)s)", n=assessment.attempt_number)
                      if assessment.attempt_number > 1 else '')
            assessment.display_name = '%s — %s%s' % (
                assessment.applicant_id.partner_name or '',
                assessment.template_id.name or '', suffix)

    @api.depends('warning_ids')
    def _compute_warning_count(self):
        for assessment in self:
            assessment.warning_count = len(assessment.warning_ids)

    @api.depends('started_on', 'template_id.duration_minutes')
    def _compute_deadline(self):
        for assessment in self:
            if assessment.started_on and assessment.template_id.duration_minutes:
                assessment.deadline = fields.Datetime.add(
                    assessment.started_on, minutes=assessment.template_id.duration_minutes)
            else:
                assessment.deadline = False

    @api.depends('submitted_on')
    def _compute_is_locked(self):
        for assessment in self:
            assessment.is_locked = bool(assessment.submitted_on)

    @api.depends('answer_ids.awarded_marks', 'answer_ids.question_type',
                 'answer_ids.is_evaluated', 'template_id.total_marks')
    def _compute_scores(self):
        for assessment in self:
            answers = assessment.answer_ids
            objective = answers.filtered(lambda a: a.question_type in OBJECTIVE_TYPES)
            subjective = answers - objective
            assessment.objective_marks = sum(objective.mapped('awarded_marks'))
            assessment.subjective_marks = sum(subjective.mapped('awarded_marks'))
            assessment.obtained_marks = (
                assessment.objective_marks + assessment.subjective_marks)
            assessment.total_marks = sum(answers.mapped('marks')) or assessment.template_id.total_marks
            assessment.pending_evaluation_count = len(
                subjective.filtered(lambda a: not a.is_evaluated))
            assessment.percentage = (
                assessment.obtained_marks / assessment.total_marks * 100
                if assessment.total_marks else 0.0)

    # ------------------------------------------------------------------
    # Assignment
    # ------------------------------------------------------------------
    @api.model
    def assign_to_applicant(self, applicant, template, **extra):
        """Create an attempt and populate it with the paper's questions.

        The state gate lives here rather than in a view: only a published paper
        may ever reach a candidate, and that has to hold however the attempt
        gets created.
        """
        if template.state not in ASSIGNABLE_STATES:
            raise UserError(_(
                "'%(paper)s' is %(state)s. Only a published question paper can be assigned.",
                paper=template.name,
                state=dict(template._fields['state'].selection).get(template.state)))
        previous = self.search_count([
            ('applicant_id', '=', applicant.id), ('template_id', '=', template.id)])
        if template.max_attempts and previous >= template.max_attempts:
            raise UserError(_(
                "%(who)s has already used all %(n)s attempts at '%(paper)s'.",
                who=applicant.partner_name, n=template.max_attempts, paper=template.name))

        questions = template.question_ids.sorted(key=lambda q: (q.sequence, q.id))

        assessment = self.create({
            'applicant_id': applicant.id,
            'template_id': template.id,
            'attempt_number': previous + 1,
            **extra,
            'answer_ids': [
                fields.Command.create({
                    'question_id': question.id,
                    'sequence': question.sequence,
                }) for question in questions
            ],
        })
        # The evaluator comes from the step the candidate is on, not from the
        # paper: the same paper can serve two positions with different POCs.
        if not assessment.invigilator_id and assessment.poc_user_id:
            assessment.invigilator_id = assessment.poc_user_id
        assessment.message_post(body=_(
            "Question paper <b>%(paper)s</b> assigned.", paper=template.name))
        if assessment.poc_user_id:
            assessment.activity_schedule(
                'mail.mail_activity_data_todo', user_id=assessment.poc_user_id.id,
                summary=_("Assessment assigned to %(who)s", who=applicant.partner_name))
        return assessment

    # ------------------------------------------------------------------
    # Attempt
    # ------------------------------------------------------------------
    def action_start(self):
        for assessment in self:
            if assessment.is_locked:
                raise UserError(_("This attempt has already been submitted."))
            assessment.write({
                'started_on': assessment.started_on or fields.Datetime.now(),
                'result_state': 'in_progress',
            })
        return True

    def action_submit(self):
        """Close the attempt and score whatever can be scored without a person."""
        for assessment in self:
            if assessment.is_locked:
                raise UserError(_("This attempt has already been submitted."))
            if not assessment.started_on:
                raise UserError(_("The attempt has not been started."))
            assessment.write({'submitted_on': fields.Datetime.now()})
            assessment.answer_ids._score_objective()
            assessment._resolve_result()
            assessment.message_post(body=_("Assessment submitted."))
            if assessment.pending_evaluation_count and assessment.poc_user_id:
                assessment.activity_schedule(
                    'mail.mail_activity_data_todo', user_id=assessment.poc_user_id.id,
                    summary=_(
                        "%(n)s answers to mark for %(who)s",
                        n=assessment.pending_evaluation_count,
                        who=assessment.applicant_id.partner_name))
        return True

    def _resolve_result(self):
        """Decide passed/failed, but only once there is nothing left to mark."""
        for assessment in self:
            if not assessment.submitted_on:
                continue
            if assessment.pending_evaluation_count:
                # A mixed or subjective paper mid-marking. Reporting a partial
                # score as a final one is how candidates get wrongly rejected.
                assessment.result_state = 'in_progress'
                continue
            if assessment.integrity_verdict == 'void':
                assessment.result_state = 'reassessment'
                continue
            threshold = assessment.template_id.pass_mark_percent
            assessment.write({
                'result_state': 'passed' if assessment.percentage >= threshold else 'failed',
                'evaluated_on': fields.Datetime.now(),
                'evaluated_by_id': self.env.uid,
            })
            assessment._on_result_resolved()

    def _is_externally_driven(self):
        """Whether something else decides where this candidate goes next.

        False here. A module that runs its own selection process overrides this
        so the two do not both move the applicant — one advancing the core
        pipeline while the other advances its own steps would leave the
        candidate in two places at once.
        """
        self.ensure_one()
        return False

    def _on_result_resolved(self):
        """Act on a final verdict, through Odoo's own recruitment pipeline.

        Passing moves the candidate one column along; failing refuses them the
        way the Refuse button does. Both are optional — a company that wants a
        human to make the call turns them off in the assessment settings.
        """
        for assessment in self:
            if assessment._is_externally_driven():
                continue
            applicant = assessment.applicant_id
            if assessment.result_state == 'passed' and get_bool_param(
                    self.env, PARAM_AUTO_ADVANCE):
                following = applicant._next_recruitment_stage()
                if following:
                    applicant.stage_id = following
                    applicant.message_post(body=_(
                        "Passed <b>%(paper)s</b> at %(pct).1f%%. Moved to <b>%(stage)s</b>.",
                        paper=assessment.template_id.name, pct=assessment.percentage,
                        stage=following.name))
            elif assessment.result_state == 'failed' and get_bool_param(
                    self.env, PARAM_AUTO_REFUSE):
                reason_id = self.env['ir.config_parameter'].sudo().get_param(
                    PARAM_REFUSE_REASON)
                reason = self.env['hr.applicant.refuse.reason'].browse(
                    int(reason_id)).exists() if reason_id else self.env.ref(
                    'etp_recruitment_suite.refuse_reason_assessment',
                    raise_if_not_found=False)
                applicant.refuse_for_reason(reason, body=_(
                    "Failed <b>%(paper)s</b> at %(scored).1f%%, below the %(needed).0f%% "
                    "required.",
                    paper=assessment.template_id.name, scored=assessment.percentage,
                    needed=assessment.template_id.pass_mark_percent))
        return True

    # ------------------------------------------------------------------
    # Integrity
    # ------------------------------------------------------------------
    def action_record_integrity(self):
        """Required before a result is published."""
        for assessment in self:
            if assessment.integrity_verdict in ('flagged', 'void') and not (
                    assessment.integrity_remarks or '').strip():
                raise UserError(_(
                    "Say what was wrong with this attempt before flagging or voiding it."))
            if assessment.integrity_verdict == 'void':
                assessment.result_state = 'reassessment'
                assessment.message_post(body=_(
                    "Attempt voided. Reason: %(reason)s", reason=assessment.integrity_remarks))
            else:
                assessment._resolve_result()
        return True

    def action_log_incident(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _("Log an Incident"),
            'res_model': 'etp.assessment.warning',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_assessment_id': self.id,
                'default_source': 'manual',
                'default_user_id': self.env.uid,
            },
        }

    def action_publish_result(self):
        for assessment in self:
            if not assessment.integrity_verdict:
                raise UserError(_(
                    "Record an integrity verdict for this attempt before publishing its result."))
            if assessment.pending_evaluation_count:
                raise UserError(_(
                    "%(n)s answers are still unmarked.", n=assessment.pending_evaluation_count))
            assessment._resolve_result()
            assessment.message_post(body=_(
                "Result published: <b>%(result)s</b> at %(pct).1f%%.",
                result=dict(RESULT_STATES).get(assessment.result_state),
                pct=assessment.percentage))
        return True


class AssessmentWarning(models.Model):
    """An integrity incident during an attempt.

    `source` is what makes the manual path and a future automated one coexist:
    the incident list, the cap and the verdict all count rows without caring
    who or what logged them.
    """
    _name = 'etp.assessment.warning'
    _description = 'Assessment Integrity Incident'
    _order = 'assessment_id, logged_on desc, id desc'

    assessment_id = fields.Many2one(
        'etp.assessment', required=True, ondelete='cascade', index=True)
    incident_type = fields.Selection(
        INCIDENT_TYPES, required=True, default='other', string="Incident")
    source = fields.Selection(
        [('manual', 'Logged by Invigilator'), ('system', 'Browser Event')],
        required=True, default='manual', index=True)
    user_id = fields.Many2one(
        'res.users', string="Logged By", default=lambda self: self.env.user)
    logged_on = fields.Datetime(default=lambda self: fields.Datetime.now(), required=True)
    remarks = fields.Text()
    evidence = fields.Binary(attachment=True)
    evidence_filename = fields.Char()

    @api.model_create_multi
    def create(self, vals_list):
        warnings = super().create(vals_list)
        for warning in warnings:
            assessment = warning.assessment_id
            assessment.message_post(body=_(
                "Integrity incident: <b>%(type)s</b>. %(remarks)s",
                type=dict(INCIDENT_TYPES).get(warning.incident_type),
                remarks=warning.remarks or ''))
            cap = assessment.template_id.warning_cap
            if cap and assessment.warning_count >= cap and not assessment.is_locked:
                # The cap counts incidents whatever logged them, so it keeps
                # working now that detection is a person rather than a model.
                assessment.action_submit()
                assessment.message_post(body=_(
                    "Incident limit of %(cap)s reached — the attempt was submitted "
                    "automatically.", cap=cap))
        return warnings
