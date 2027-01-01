"""Write a question paper from a job description."""
import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

SYSTEM = """You write recruitment assessment papers.

Given a job description, produce questions that distinguish a candidate who
has done this work from one who has only read about it. Prefer questions with
a defensible right answer over questions of opinion. Do not ask about trivia,
version numbers, or anything answerable by a single web search.

For a single_choice question give exactly four options, exactly one correct.
For a true_false question give exactly two options, True and False, one
correct. For long_answer give no options and instead put what a strong answer
must contain in "explanation".

Return JSON with exactly this shape:
{
  "sections": [
    {
      "name": "Section title",
      "questions": [
        {
          "name": "short reference, e.g. PY-01",
          "prompt": "the question as the candidate reads it",
          "question_type": "single_choice" | "true_false" | "long_answer",
          "marks": number,
          "explanation": "marking notes, required for long_answer",
          "options": [{"name": "option text", "is_correct": true}]
        }
      ]
    }
  ]
}
"""

TYPES = ('single_choice', 'true_false', 'long_answer')


class AssessmentAiWizard(models.TransientModel):
    _name = 'etp.assessment.ai.wizard'
    _description = 'Generate a Question Paper with AI'

    template_id = fields.Many2one(
        'etp.assessment.template', string="Question Paper",
        required=True, ondelete='cascade')
    job_id = fields.Many2one('hr.job', string="Job Position")
    jd_text = fields.Text(
        string="Job Description", required=True,
        help="What the model writes against. Pulled from the position when "
             "there is one; edit it freely — this text is not saved back.")
    topic = fields.Char(string="Subjects to Cover")
    objective_count = fields.Integer(string="Multiple-Choice Questions", default=6)
    subjective_count = fields.Integer(string="Written Questions", default=2)
    objective_marks = fields.Float(string="Marks per MCQ", default=2.0)
    subjective_marks = fields.Float(string="Marks per Written", default=10.0)
    difficulty = fields.Selection(
        [('easy', 'Easy'), ('medium', 'Medium'), ('hard', 'Hard')],
        default='medium', required=True)
    replace_existing = fields.Boolean(
        string="Replace What Is There",
        help="Delete the paper's current sections and questions first. Off, "
             "the generated ones are added after them.")

    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        template = self.env['etp.assessment.template'].browse(
            self.env.context.get('active_id'))
        if template.exists():
            values['template_id'] = template.id
            job = template.job_id
            if job:
                values['job_id'] = job.id
                values['jd_text'] = self._plain(job)
            values.setdefault('topic', template.topic or '')
        return values

    @api.onchange('job_id')
    def _onchange_job_id(self):
        if self.job_id:
            self.jd_text = self._plain(self.job_id)

    @staticmethod
    def _plain(job):
        import re
        parts = [job.name or '']
        for field in ('description', 'responsibilities', 'requirements'):
            value = getattr(job, field, False)
            if value:
                parts.append(re.sub(r'<[^>]+>', ' ', str(value)))
        return '\n\n'.join(p.strip() for p in parts if p and p.strip())

    # ------------------------------------------------------------------
    def action_generate(self):
        self.ensure_one()
        Llm = self.env['etp.llm']
        Llm._assert_ready()
        if self.objective_count < 0 or self.subjective_count < 0:
            raise UserError(_("A question count cannot be negative."))
        if not (self.objective_count or self.subjective_count):
            raise UserError(_("Ask for at least one question."))
        if self.template_id.state != 'draft':
            raise UserError(_(
                "This paper is %(state)s. Put it back to draft before "
                "rewriting its questions.", state=self.template_id.state))

        user = '\n\n'.join(filter(None, [
            'JOB DESCRIPTION\n%s' % self.jd_text,
            'SUBJECTS\n%s' % self.topic if self.topic else '',
            'ASK FOR\n'
            '%s single_choice or true_false questions worth %s marks each.\n'
            '%s long_answer questions worth %s marks each.\n'
            'Difficulty: %s.' % (
                self.objective_count, self.objective_marks,
                self.subjective_count, self.subjective_marks, self.difficulty),
        ]))
        answer = Llm.chat(SYSTEM, user, as_json=True)
        created = self._apply(answer)
        if not created:
            raise UserError(_(
                "The model returned no usable questions. Try again, or give "
                "it a fuller job description."))
        self.template_id.message_post(body=_(
            "<b>%(n)s question(s) generated by AI</b> from the job description.",
            n=created))
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'etp.assessment.template',
            'res_id': self.template_id.id,
            'view_mode': 'form',
            'target': 'current',
        }

    def _apply(self, answer):
        """Turn the model's JSON into sections and questions.

        Every question is validated before it is written: a choice question
        with no correct option, or marks the model invented, would otherwise
        become a paper that silently scores wrong.
        """
        self.ensure_one()
        Section = self.env['etp.assessment.template.section']
        Question = self.env['etp.assessment.template.question']
        template = self.template_id

        if self.replace_existing:
            Question.search([('template_id', '=', template.id)]).unlink()
            Section.search([('template_id', '=', template.id)]).unlink()

        created = 0
        for s_index, raw_section in enumerate(answer.get('sections') or [], start=1):
            questions = raw_section.get('questions') or []
            if not questions:
                continue
            section = Section.create({
                'template_id': template.id,
                'name': (raw_section.get('name') or _('Section %s', s_index))[:120],
                'sequence': s_index * 10,
            })
            for q_index, raw in enumerate(questions, start=1):
                values = self._question_values(raw, section, q_index)
                if values:
                    Question.create(values)
                    created += 1
        return created

    def _question_values(self, raw, section, sequence):
        """One question, or nothing if it cannot be trusted."""
        prompt = (raw.get('prompt') or '').strip()
        if not prompt:
            return None
        qtype = raw.get('question_type')
        if qtype not in TYPES:
            qtype = 'long_answer' if not raw.get('options') else 'single_choice'

        options = []
        if qtype in ('single_choice', 'true_false'):
            for option in raw.get('options') or []:
                text = (option.get('name') or '').strip()
                if text:
                    options.append((0, 0, {
                        'name': text[:250],
                        'is_correct': bool(option.get('is_correct')),
                    }))
            # The base module already rejects these, but failing here keeps
            # one bad question from aborting the whole paper.
            if len(options) < 2 or not any(o[2]['is_correct'] for o in options):
                _logger.info("etp_recruitment_ai: dropped a choice question "
                             "with no usable answer key")
                return None

        default_marks = (self.subjective_marks if qtype == 'long_answer'
                         else self.objective_marks)
        try:
            marks = float(raw.get('marks') or default_marks)
        except (TypeError, ValueError):
            marks = default_marks

        return {
            'template_id': section.template_id.id,
            'section_id': section.id,
            'sequence': sequence * 10,
            'name': (raw.get('name') or 'Q%s' % sequence)[:64],
            'prompt': prompt,
            'question_type': qtype,
            'marks': marks or default_marks,
            'option_ids': options,
        }
