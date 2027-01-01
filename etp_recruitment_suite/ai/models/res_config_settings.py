from odoo import api, fields, models

from .llm import PROVIDERS, PROVIDER_SELECTION

P = 'etp_recruitment_ai.'

DEFAULT_RESUME_PROMPT = """You are screening a CV for a specific role.

Score how well the candidate fits, from 0 to 100. Judge only what the CV
actually evidences: years in the relevant work, the depth of that work, and
whether the responsibilities the role asks for have been done before.

Do not reward length, formatting or confident wording. Do not infer a skill
from a job title alone. Treat an unexplained gap as a question, not a fault.

Return JSON with exactly these keys:
  score       number 0-100
  verdict     "pass" or "fail"
  summary     two or three sentences a recruiter can act on
  strengths   array of short strings
  gaps        array of short strings
"""


class ResConfigSettings(models.TransientModel):
    """AI settings, on the Assessment page next to the rest of the suite."""
    _inherit = 'res.config.settings'

    ai_enabled = fields.Boolean(
        string="AI Features",
        config_parameter=P + 'enabled',
        help="Until this is on and a key is saved, none of the AI buttons "
             "appear and no answer is scored by a model.")
    ai_provider = fields.Selection(
        PROVIDER_SELECTION, string="Provider", default='anthropic',
        config_parameter=P + 'provider')
    ai_api_key = fields.Char(
        string="API Key", config_parameter=P + 'api_key',
        help="Stored as a system parameter, readable only by administrators.")
    ai_model = fields.Char(
        string="Model", config_parameter=P + 'model',
        help="Left empty, the provider's default is used. Model names change "
             "faster than this module does — set the one your key can reach.")
    ai_base_url = fields.Char(
        string="API Base URL", config_parameter=P + 'base_url',
        help="Left empty, the provider's own endpoint is used. Required for "
             "a self-hosted or otherwise OpenAI-compatible endpoint.")
    ai_max_tokens = fields.Integer(
        string="Max Response Tokens", default=4096,
        config_parameter=P + 'max_tokens')

    # Char, not Text: res.config.settings only accepts boolean, integer, float,
    # char, selection, many2one and datetime for a config_parameter field, and
    # a Text one makes default_get raise before the page can even open. Char is
    # unbounded, so the prompt loses nothing; the view gives it a textarea.
    ai_resume_prompt = fields.Char(
        string="Resume Screening Prompt",
        default=DEFAULT_RESUME_PROMPT,
        config_parameter=P + 'resume_prompt',
        help="What the model is told before it reads a CV. The job's own "
             "description and requirements are appended automatically.")
    ai_resume_pass_score = fields.Float(
        string="Resume Pass Mark", default=60.0,
        config_parameter=P + 'resume_pass_score',
        help="At or above this, the screening counts as a pass.")
    ai_resume_advance = fields.Boolean(
        string="Advance on Resume Pass", default=False,
        config_parameter=P + 'resume_advance',
        help="Move the candidate to the next recruitment stage when the CV "
             "passes. Off by default: most companies want a person to look "
             "first.")
    ai_resume_refuse = fields.Boolean(
        string="Refuse on Resume Fail", default=False,
        config_parameter=P + 'resume_refuse',
        help="Refuse the application when the CV fails, the same way the "
             "Refuse button does — with a reason, archived, and reversible.")

    ai_score_answers = fields.Boolean(
        string="Score Written Answers", default=False,
        config_parameter=P + 'score_answers',
        help="Let the model mark subjective answers instead of waiting for "
             "an evaluator. A model mark is an ordinary evaluation record, so "
             "a person can re-mark over the top of it at any time.")
    ai_score_on_submit = fields.Boolean(
        string="Score on Submit", default=False,
        config_parameter=P + 'score_on_submit',
        help="Mark an attempt the moment the candidate submits it, rather "
             "than when someone presses Score with AI.")

    # Shown next to the provider so nobody has to guess what a blank URL means.
    ai_provider_hint = fields.Char(compute='_compute_ai_provider_hint')

    @api.depends('ai_provider')
    def _compute_ai_provider_hint(self):
        for record in self:
            spec = PROVIDERS.get(record.ai_provider)
            record.ai_provider_hint = (
                "Defaults: %s · %s" % (spec[2] or 'no default endpoint', spec[3] or 'no default model')
            ) if spec else ''

    def action_ai_test_connection(self):
        """Prove the key works before anyone relies on it."""
        self.ensure_one()
        self.env['etp.llm'].chat(
            "You are a connection test. Answer in four words or fewer.",
            "Reply with: connection ok")
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'type': 'success',
                'message': "The provider answered. AI is ready to use.",
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }
