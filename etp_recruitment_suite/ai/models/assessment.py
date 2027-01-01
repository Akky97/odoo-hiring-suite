"""Let the model mark the written answers a person would otherwise wait on."""
import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

SYSTEM = """You are marking one written answer from a recruitment assessment.

Award marks on substance: does the answer address what was asked, is it
correct, and does it show the understanding the question is testing. Ignore
spelling, grammar and length. A short correct answer beats a long vague one.
An answer that is confidently wrong scores below one that is incomplete but
right as far as it goes.

Award between 0 and the maximum. Do not exceed the maximum.

Return JSON with exactly these keys:
  marks    number
  remarks  one or two sentences justifying the mark, addressed to the recruiter
"""


class Assessment(models.Model):
    _inherit = 'etp.assessment'

    ai_enabled = fields.Boolean(compute='_compute_ai_enabled')
    ai_scoring_available = fields.Boolean(compute='_compute_ai_enabled')

    def _compute_ai_enabled(self):
        param = self.env['ir.config_parameter'].sudo()
        enabled = self.env['etp.llm']._is_enabled()
        allowed = enabled and (
            param.get_param('etp_recruitment_ai.score_answers') or '').lower() not in (
            '', '0', 'false')
        for assessment in self:
            assessment.ai_enabled = enabled
            assessment.ai_scoring_available = allowed

    # ------------------------------------------------------------------
    def action_ai_score(self):
        """Mark every answer still waiting on a person."""
        self.ensure_one()
        self.env['etp.llm']._assert_ready()
        if not self.submitted_on:
            raise UserError(_("This attempt has not been submitted yet."))
        marked = self._ai_score_pending()
        if not marked:
            raise UserError(_("There is nothing left to mark on this attempt."))
        return True

    def _ai_score_pending(self):
        """Score the unmarked subjective answers. Returns how many were marked.

        Runs as superuser on purpose. Marks are gated to the assigned POC or a
        recruitment manager, and the usual caller here is a candidate pressing
        Submit through a tokenised link with no Odoo user at all.
        """
        self.ensure_one()
        Llm = self.env['etp.llm']
        cfg = Llm._config()
        pending = self.answer_ids.filtered(
            lambda a: not a.is_evaluated and a.question_id.question_type not in (
                'single_choice', 'multiple_choice', 'true_false'))
        if not pending:
            return 0

        marks = []
        for answer in pending:
            given = (answer.text_answer or '').strip()
            if not given:
                # Unanswered is zero without asking a model to confirm it.
                marks.append({
                    'answer_id': answer.id, 'marks': 0.0,
                    'remarks': 'Scored by AI: no answer given.',
                })
                continue
            try:
                verdict = Llm.chat(SYSTEM, self._ai_answer_prompt(answer), as_json=True)
            except UserError as exc:
                # One bad answer must not strand the rest of the paper; the
                # attempt simply stays pending for a person.
                _logger.warning("etp_recruitment_ai: answer %s not scored: %s",
                                answer.id, exc)
                continue
            awarded = self._ai_clamp(verdict.get('marks'), answer.marks)
            marks.append({
                'answer_id': answer.id, 'marks': awarded,
                'remarks': 'Scored by AI (%s / %s). %s' % (
                    cfg['provider'], cfg['model'], verdict.get('remarks') or ''),
            })

        if not marks:
            return 0
        # OdooBot as the evaluator: the marks were not awarded by a person,
        # and attributing them to whoever happened to trigger the run would
        # put their name on an opinion they never formed.
        evaluator = self.env.ref('base.user_root')
        self.env['etp.assessment.manual.mark'].sudo().create([
            dict(vals, assessment_id=self.id, evaluator_id=evaluator.id)
            for vals in marks
        ])
        self.message_post(body=_(
            "<b>%(n)s answer(s) scored by AI</b> using %(model)s.",
            n=len(marks), model=cfg['model']))
        return len(marks)

    def _ai_answer_prompt(self, answer):
        self.ensure_one()
        question = answer.question_id
        return '\n\n'.join([
            'QUESTION\n%s' % self._ai_plain(question.prompt),
            'MAXIMUM MARKS\n%s' % answer.marks,
            'MODEL ANSWER / MARKING NOTES\n%s' % (
                self._ai_plain(getattr(question, 'explanation', False))
                or 'None supplied — judge on subject knowledge.'),
            "CANDIDATE'S ANSWER\n%s" % (answer.text_answer or ''),
        ])

    # ------------------------------------------------------------------
    def action_submit(self):
        """Score on submit, when the company asked for that."""
        result = super().action_submit()
        param = self.env['ir.config_parameter'].sudo()
        on = lambda key: (param.get_param(key) or '').lower() not in ('', '0', 'false')
        if not (self.env['etp.llm']._is_enabled()
                and on('etp_recruitment_ai.score_answers')
                and on('etp_recruitment_ai.score_on_submit')):
            return result
        for assessment in self:
            try:
                assessment._ai_score_pending()
            except UserError as exc:
                # The submission itself must still succeed: the candidate has
                # finished and their answers are saved either way.
                _logger.warning("etp_recruitment_ai: could not score %s: %s",
                                assessment.id, exc)
        return result

    # ------------------------------------------------------------------
    @staticmethod
    def _ai_clamp(value, maximum):
        try:
            awarded = float(value)
        except (TypeError, ValueError):
            return 0.0
        return max(0.0, min(awarded, maximum or 0.0))

    @staticmethod
    def _ai_plain(html):
        if not html:
            return ''
        import re
        return re.sub(r'<[^>]+>', ' ', str(html)).strip()


class AssessmentTemplate(models.Model):
    """The paper only needs to know whether to offer the generator."""
    _inherit = 'etp.assessment.template'

    ai_enabled = fields.Boolean(compute='_compute_ai_enabled')

    def _compute_ai_enabled(self):
        enabled = self.env['etp.llm']._is_enabled()
        for template in self:
            template.ai_enabled = enabled
