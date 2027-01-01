from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from .assessment_question_bank import QUESTION_TYPES, OBJECTIVE_TYPES, DIFFICULTIES


class AssessmentQuestionWizard(models.TransientModel):
    """Write questions into a paper, one after another, without leaving the dialog.

    Exists because adding questions through an inline list does not work: the
    prompt is required and is a rich-text field, which an editable row has
    nowhere to put. So a row could never be saved — the list offered an action
    it could not complete.

    "Add & Next" saves the question and re-opens this dialog on the same paper
    and section with the fields cleared, which is how a paper actually gets
    written: name the section once, then keep typing questions.
    """
    _name = 'etp.assessment.question.wizard'
    _description = 'Add Questions to a Question Paper'

    template_id = fields.Many2one(
        'etp.assessment.template', string="Question Paper", required=True,
        ondelete='cascade', readonly=True)
    paper_state = fields.Selection(related='template_id.state')

    # The section is chosen once and carried across every re-open. Typing a new
    # name creates it, so a fresh paper does not need a separate trip to make
    # the section first.
    section_id = fields.Many2one(
        'etp.assessment.template.section', string="Section",
        domain="[('template_id', '=', template_id)]")
    new_section_name = fields.Char(
        string="Or New Section",
        help="Leave the section above empty and type a name here to create it.")
    section_summary = fields.Char(compute='_compute_section_summary', string="This Section")
    added_count = fields.Integer(
        string="Added So Far", readonly=True, default=0,
        help="Questions written into this paper since the dialog was opened.")

    name = fields.Char(string="Reference", help="Short label, for finding it again.")
    prompt = fields.Html(string="Question", sanitize=True)
    question_type = fields.Selection(QUESTION_TYPES, required=True, default='single_choice')
    is_objective = fields.Boolean(compute='_compute_is_objective')
    topic = fields.Char(string="Subject / Topic")
    difficulty = fields.Selection(DIFFICULTIES, default='medium')
    marks = fields.Float(default=1.0, required=True)
    negative_marks = fields.Float(default=0.0)
    explanation = fields.Html(sanitize=True)
    option_ids = fields.One2many(
        'etp.assessment.question.wizard.option', 'wizard_id', string="Answer Options")

    @api.depends('question_type')
    def _compute_is_objective(self):
        for wizard in self:
            wizard.is_objective = wizard.question_type in OBJECTIVE_TYPES

    @api.depends('section_id', 'new_section_name', 'template_id')
    def _compute_section_summary(self):
        for wizard in self:
            section = wizard.section_id
            if section:
                wizard.section_summary = _(
                    "%(name)s — %(n)s questions, %(marks)s marks",
                    name=section.name, n=section.question_count, marks=section.total_marks)
            elif wizard.new_section_name:
                wizard.section_summary = _("%(name)s (new)", name=wizard.new_section_name)
            else:
                wizard.section_summary = _("No section chosen yet")

    @api.onchange('question_type')
    def _onchange_question_type(self):
        """True/False writes its own options; subjective types have none."""
        if self.question_type == 'true_false':
            self.option_ids = [
                fields.Command.clear(),
                fields.Command.create({'name': 'True', 'is_correct': True, 'sequence': 10}),
                fields.Command.create({'name': 'False', 'is_correct': False, 'sequence': 20}),
            ]
        elif self.question_type not in OBJECTIVE_TYPES:
            self.option_ids = [fields.Command.clear()]
        elif not self.option_ids:
            # A blank pair to type into rather than an empty box to puzzle over.
            self.option_ids = [
                fields.Command.create({'name': '', 'sequence': 10}),
                fields.Command.create({'name': '', 'sequence': 20}),
            ]

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------
    def _validate(self):
        self.ensure_one()
        if self.paper_state != 'draft':
            raise UserError(_(
                "'%(paper)s' is published. Put it back to draft before changing its questions.",
                paper=self.template_id.name))
        if not (self.prompt or '').strip() or self.prompt in ('<p><br></p>', '<p></p>'):
            raise ValidationError(_("Write the question itself before adding it."))
        if not self.section_id and not (self.new_section_name or '').strip():
            raise ValidationError(_(
                "Choose a section, or type a name to create one — every question belongs to one."))
        if self.marks <= 0:
            raise ValidationError(_("A question has to be worth more than zero marks."))
        if self.is_objective:
            filled = self.option_ids.filtered(lambda o: (o.name or '').strip())
            if len(filled) < 2:
                raise ValidationError(_(
                    "A choice question needs at least two options with text in them."))
            correct = filled.filtered('is_correct')
            if not correct:
                raise ValidationError(_("Tick which option is the correct answer."))
            if self.question_type in ('single_choice', 'true_false') and len(correct) > 1:
                raise ValidationError(_(
                    "This question allows one answer, but %(n)s options are ticked correct.",
                    n=len(correct)))

    def _resolve_section(self):
        """The section to file under, creating it if a name was typed."""
        self.ensure_one()
        if self.section_id:
            return self.section_id
        existing = self.env['etp.assessment.template.section'].search([
            ('template_id', '=', self.template_id.id),
            ('name', '=ilike', self.new_section_name.strip()),
        ], limit=1)
        if existing:
            return existing
        last = max(self.template_id.section_ids.mapped('sequence') or [0])
        return self.env['etp.assessment.template.section'].create({
            'template_id': self.template_id.id,
            'name': self.new_section_name.strip(),
            'sequence': last + 10,
        })

    def _create_question(self):
        self.ensure_one()
        self._validate()
        section = self._resolve_section()
        last = max(self.template_id.question_ids.mapped('sequence') or [0])
        question = self.env['etp.assessment.template.question'].create({
            'template_id': self.template_id.id,
            'section_id': section.id,
            'sequence': last + 10,
            'name': self.name or _("Q%(n)s", n=self.template_id.question_count + 1),
            'prompt': self.prompt,
            'question_type': self.question_type,
            'topic': self.topic or section.name,
            'difficulty': self.difficulty,
            'marks': self.marks,
            'negative_marks': self.negative_marks,
            'explanation': self.explanation,
            'option_ids': [
                fields.Command.create({
                    'name': option.name.strip(),
                    'sequence': option.sequence,
                    'is_correct': option.is_correct,
                }) for option in self.option_ids.filtered(lambda o: (o.name or '').strip())
            ] if self.is_objective else [],
        })
        return question, section

    # ------------------------------------------------------------------
    # Buttons
    # ------------------------------------------------------------------
    def action_add_and_next(self):
        """Save this question and come straight back for the next one."""
        self.ensure_one()
        question, section = self._create_question()
        return {
            'type': 'ir.actions.act_window',
            'name': _("Add Question — %(paper)s", paper=self.template_id.name),
            'res_model': 'etp.assessment.question.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_template_id': self.template_id.id,
                'default_section_id': section.id,
                'default_added_count': self.added_count + 1,
                'default_question_type': self.question_type,
                'default_marks': self.marks,
                'default_negative_marks': self.negative_marks,
                'default_difficulty': self.difficulty,
            },
        }

    def action_add_and_close(self):
        self.ensure_one()
        self._create_question()
        return {'type': 'ir.actions.act_window_close'}


class AssessmentQuestionWizardOption(models.TransientModel):
    _name = 'etp.assessment.question.wizard.option'
    _description = 'Answer Option Being Written'
    _order = 'sequence, id'

    wizard_id = fields.Many2one(
        'etp.assessment.question.wizard', required=True, ondelete='cascade')
    name = fields.Char(string="Option")
    sequence = fields.Integer(default=10)
    is_correct = fields.Boolean(string="Correct")
