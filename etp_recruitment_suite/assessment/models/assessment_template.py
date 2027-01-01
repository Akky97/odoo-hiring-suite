from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from .assessment_question_bank import QUESTION_TYPES, OBJECTIVE_TYPES, DIFFICULTIES

PAPER_STATES = [
    ('draft', 'Draft'),
    ('published', 'Published'),
    ('archived', 'Archived'),
]

# Only a published paper reaches a candidate. This is a readiness flag, not an
# approval chain: whoever writes the paper decides when it is finished.
ASSIGNABLE_STATES = ('published',)

FORM_STEPS = [
    ('details', 'Paper Details'),
    ('questions', 'Sections & Questions'),
]


class AssessmentTemplate(models.Model):
    """A question paper: what gets asked, for how long, and out of how much.

    Authored in two steps rather than one long form — settle the name, timing
    and instructions first, then write the sections and their questions. The
    `form_step` field drives which half of the form is on screen; both halves
    live on the same record, so nothing is held in a wizard waiting to be lost.

    Who marks it is deliberately not here. Evaluation ownership is a property of
    the step a candidate is on, not of the paper, so the same paper can be used
    by two positions with different evaluators.
    """
    _name = 'etp.assessment.template'
    _description = 'Question Paper'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'name'

    name = fields.Char(string="Question Paper", required=True, tracking=True)
    state = fields.Selection(
        PAPER_STATES, default='draft', required=True, index=True, tracking=True)
    form_step = fields.Selection(
        FORM_STEPS, default='details', required=True, copy=False,
        help="Which half of the authoring form is on screen.")

    job_id = fields.Many2one(
        'hr.job', string="Job Position", ondelete='set null', index=True, tracking=True,
        help="Leave empty for a paper reusable across positions.")
    topic = fields.Char(string="Subject / Topic")
    description = fields.Html(
        string="Attempt Instructions", sanitize=True,
        help="Shown to the candidate before they start.")

    duration_minutes = fields.Integer(string="Duration (Minutes)", default=60)
    max_attempts = fields.Integer(
        string="Maximum Attempts", default=1, help="Zero means unlimited.")
    pass_mark_percent = fields.Float(string="Passing Marks (%)", default=50.0)

    section_ids = fields.One2many(
        'etp.assessment.template.section', 'template_id', string="Sections", copy=True)
    question_ids = fields.One2many(
        'etp.assessment.template.question', 'template_id', string="Questions", copy=True)

    # Kept because the engine needs them — the attempt's evaluation type, the
    # portal page and the invitation email all read these — but computed from
    # the questions, so they are never typed in and stay off the form.
    assessment_type = fields.Selection(
        [('objective', 'Objective'), ('subjective', 'Subjective'),
         ('mixed', 'Mixed (Objective + Subjective)')],
        compute='_compute_assessment_type', store=True)
    question_count = fields.Integer(compute='_compute_totals', store=True)
    total_marks = fields.Float(compute='_compute_totals', store=True)
    section_count = fields.Integer(compute='_compute_totals', store=True)

    # Deterministic integrity controls — browser events, not inference.
    require_fullscreen = fields.Boolean(default=True)
    block_copy_paste = fields.Boolean(default=True)
    detect_tab_switch = fields.Boolean(
        string="Flag Tab Switching", default=True,
        help="Raises an incident when the candidate leaves the test window.")
    warning_cap = fields.Integer(
        string="Incident Limit", default=0,
        help="Submit the attempt automatically once this many incidents are logged. "
             "Zero means no limit.")

    attempt_count = fields.Integer(compute='_compute_attempt_count')
    active = fields.Boolean(default=True)
    company_id = fields.Many2one(
        'res.company', default=lambda self: self.env.company, index=True)

    _pass_mark_range = models.Constraint(
        'CHECK (pass_mark_percent >= 0 AND pass_mark_percent <= 100)',
        "The passing mark is a percentage, so it has to be between 0 and 100.",
    )
    _duration_positive = models.Constraint(
        'CHECK (duration_minutes >= 0)', "A duration cannot be negative.")
    _attempts_positive = models.Constraint(
        'CHECK (max_attempts >= 0)',
        "Enter zero for unlimited attempts, not a negative number.")

    @api.depends('question_ids.question_type')
    def _compute_assessment_type(self):
        for template in self:
            types = set(template.question_ids.mapped('question_type'))
            objective = bool(types & set(OBJECTIVE_TYPES))
            subjective = bool(types - set(OBJECTIVE_TYPES))
            if objective and subjective:
                template.assessment_type = 'mixed'
            elif subjective:
                template.assessment_type = 'subjective'
            else:
                template.assessment_type = 'objective'

    @api.depends('question_ids.marks', 'section_ids')
    def _compute_totals(self):
        for template in self:
            template.question_count = len(template.question_ids)
            template.total_marks = sum(template.question_ids.mapped('marks'))
            template.section_count = len(template.section_ids)

    def _compute_attempt_count(self):
        counts = dict(self.env['etp.assessment']._read_group(
            [('template_id', 'in', self.ids)], ['template_id'], ['__count'],
        ))
        for template in self:
            template.attempt_count = counts.get(template, 0)

    # ------------------------------------------------------------------
    # Authoring steps
    # ------------------------------------------------------------------
    def action_step_questions(self):
        """Save the details and move on to writing the questions."""
        for template in self:
            if not template.name:
                raise UserError(_("Give the paper a name first."))
            template.form_step = 'questions'
        return True

    def action_step_details(self):
        self.write({'form_step': 'details'})
        return True

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        """A paper written for a position is that position's paper.

        Without this the link is one-directional: the paper knows its job, the
        job does not know its paper, and someone has to remember to set the
        field on the position as well. Only filled when the position has none,
        so an existing paper is never silently replaced.
        """
        papers = super().create(vals_list)
        papers._link_to_job()
        return papers

    def write(self, vals):
        res = super().write(vals)
        if 'job_id' in vals:
            self._link_to_job()
        return res

    def _link_to_job(self):
        for paper in self:
            job = paper.job_id
            if job and not job.assessment_template_id:
                job.assessment_template_id = paper.id
        return True

    def action_publish(self):
        """Make the paper assignable. No approver — just a readiness check."""
        for template in self:
            if not template.question_ids:
                raise UserError(_(
                    "'%(paper)s' has no questions yet, so there is nothing to publish.",
                    paper=template.name))
            unsectioned = template.question_ids.filtered(lambda q: not q.section_id)
            if template.section_ids and unsectioned:
                raise UserError(_(
                    "%(n)s questions are not in a section yet: %(names)s.",
                    n=len(unsectioned), names=', '.join(unsectioned.mapped('name')[:5])))
            template.state = 'published'
            # Publishing is the point the paper becomes usable, so it is also
            # the point to claim the position if it still has no paper.
            template._link_to_job()
            template.message_post(body=_("Question paper published."))
        return True

    def action_reset_to_draft(self):
        for template in self:
            if template.attempt_count:
                raise UserError(_(
                    "Candidates have already sat '%(paper)s'. Archive it and duplicate it "
                    "instead — editing a paper people have taken makes their results "
                    "unreadable.", paper=template.name))
            template.state = 'draft'
        return True

    def action_archive_paper(self):
        self.write({'state': 'archived', 'active': False})
        return True

    def action_view_attempts(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _("Attempts"),
            'res_model': 'etp.assessment',
            'view_mode': 'list,form',
            'domain': [('template_id', '=', self.id)],
        }

    def action_open_question_wizard(self):
        """Open the writing dialog, pre-filled with the last section used."""
        self.ensure_one()
        if self.state != 'draft':
            raise UserError(_(
                "'%(paper)s' is published. Put it back to draft to change its questions.",
                paper=self.name))
        last_section = self.section_ids.sorted(key=lambda s: (s.sequence, s.id))[-1:]
        return {
            'type': 'ir.actions.act_window',
            'name': _("Add Question — %(paper)s", paper=self.name),
            'res_model': 'etp.assessment.question.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_template_id': self.id,
                'default_section_id': last_section.id if last_section else False,
            },
        }

    def action_open_bank_picker(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _("Add from Question Bank"),
            'res_model': 'etp.assessment.bank.picker',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_template_id': self.id},
        }


class AssessmentTemplateSection(models.Model):
    """A named part of a question paper.

    Questions hang off a section rather than carrying a free-text label, so
    renaming "Aptitude" to "Reasoning" is one edit instead of forty, and the
    candidate's paper can be grouped without string-matching.
    """
    _name = 'etp.assessment.template.section'
    _description = 'Question Paper Section'
    _order = 'template_id, sequence, id'

    template_id = fields.Many2one(
        'etp.assessment.template', required=True, ondelete='cascade', index=True)
    name = fields.Char(string="Section", required=True, translate=True)
    sequence = fields.Integer(default=10)
    description = fields.Text(
        string="Section Instructions",
        help="Shown above this section's questions.")
    question_ids = fields.One2many(
        'etp.assessment.template.question', 'section_id', string="Questions")
    question_count = fields.Integer(compute='_compute_section_totals')
    total_marks = fields.Float(compute='_compute_section_totals')

    @api.depends('question_ids.marks')
    def _compute_section_totals(self):
        for section in self:
            section.question_count = len(section.question_ids)
            section.total_marks = sum(section.question_ids.mapped('marks'))

    @api.depends('name', 'template_id.name')
    def _compute_display_name(self):
        for section in self:
            section.display_name = section.name or ''


class AssessmentTemplateQuestion(models.Model):
    """A question as it appears on one paper.

    Copied from the bank rather than referenced, so editing the bank later
    cannot change a paper candidates have already sat. The link back to the
    bank entry is kept for traceability only.
    """
    _name = 'etp.assessment.template.question'
    _description = 'Question Paper Question'
    _order = 'template_id, sequence, id'

    template_id = fields.Many2one(
        'etp.assessment.template', required=True, ondelete='cascade', index=True)
    section_id = fields.Many2one(
        'etp.assessment.template.section', string="Section", ondelete='set null', index=True,
        domain="[('template_id', '=', template_id)]")
    bank_question_id = fields.Many2one(
        'etp.assessment.question.bank', string="From Bank", ondelete='set null',
        help="Where this question came from. Edits here do not flow back.")
    sequence = fields.Integer(default=10)
    name = fields.Char(string="Reference", required=True)
    prompt = fields.Html(string="Question", required=True, sanitize=True)
    question_type = fields.Selection(QUESTION_TYPES, required=True, default='single_choice')
    is_objective = fields.Boolean(compute='_compute_is_objective', store=True)
    topic = fields.Char(string="Subject / Topic")
    difficulty = fields.Selection(DIFFICULTIES, default='medium')
    marks = fields.Float(default=1.0, required=True)
    negative_marks = fields.Float(default=0.0)
    explanation = fields.Html(sanitize=True)
    option_ids = fields.One2many(
        'etp.assessment.template.option', 'question_id', string="Options", copy=True)

    _marks_positive = models.Constraint(
        'CHECK (marks > 0)', "A question has to be worth more than zero marks.")
    _negative_marks_positive = models.Constraint(
        'CHECK (negative_marks >= 0)',
        "Enter negative marking as a positive number — it is subtracted, not added.")

    @api.depends('question_type')
    def _compute_is_objective(self):
        for question in self:
            question.is_objective = question.question_type in OBJECTIVE_TYPES

    @api.onchange('question_type')
    def _onchange_question_type_true_false(self):
        """True/False is a two-option single choice; pre-fill them."""
        if self.question_type == 'true_false' and not self.option_ids:
            self.option_ids = [
                fields.Command.create({'name': 'True', 'is_correct': True, 'sequence': 10}),
                fields.Command.create({'name': 'False', 'is_correct': False, 'sequence': 20}),
            ]

    @api.constrains('question_type', 'option_ids')
    def _check_options(self):
        for question in self:
            if question.is_objective and not question.option_ids.filtered('is_correct'):
                raise ValidationError(_(
                    "Mark the correct option for '%(q)s'.", q=question.name))


class AssessmentTemplateOption(models.Model):
    _name = 'etp.assessment.template.option'
    _description = 'Question Paper Option'
    _order = 'question_id, sequence, id'

    question_id = fields.Many2one(
        'etp.assessment.template.question', required=True, ondelete='cascade', index=True)
    name = fields.Char(string="Option", required=True)
    sequence = fields.Integer(default=10)
    is_correct = fields.Boolean(string="Correct")


class AssessmentBankPicker(models.TransientModel):
    """Pull questions out of the bank and onto a paper section."""
    _name = 'etp.assessment.bank.picker'
    _description = 'Add Questions from Bank'

    template_id = fields.Many2one(
        'etp.assessment.template', required=True, ondelete='cascade')
    section_id = fields.Many2one(
        'etp.assessment.template.section', string="Add to Section",
        domain="[('template_id', '=', template_id)]")
    question_ids = fields.Many2many(
        'etp.assessment.question.bank', string="Questions",
        domain="[('active', '=', True)]")

    def action_add(self):
        self.ensure_one()
        if self.template_id.state != 'draft':
            raise UserError(_("Only a draft paper can have questions added to it."))
        if not self.question_ids:
            raise UserError(_("Pick at least one question."))
        last = max(self.template_id.question_ids.mapped('sequence') or [0])
        self.env['etp.assessment.template.question'].create([{
            'template_id': self.template_id.id,
            'section_id': self.section_id.id or False,
            'bank_question_id': question.id,
            'sequence': last + (index + 1) * 10,
            'name': question.name,
            'prompt': question.prompt,
            'question_type': question.question_type,
            'topic': question.topic,
            'difficulty': question.difficulty,
            'marks': question.marks,
            'negative_marks': question.negative_marks,
            'explanation': question.explanation,
            'option_ids': [
                fields.Command.create({
                    'name': option.name,
                    'sequence': option.sequence,
                    'is_correct': option.is_correct,
                }) for option in question.option_ids
            ],
        } for index, question in enumerate(self.question_ids)])
        return {'type': 'ir.actions.act_window_close'}
