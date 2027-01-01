"""One place that talks to a language model.

Five vendors, three wire formats. OpenAI, xAI and Alibaba all speak the
OpenAI chat-completions shape, so they share a code path and any other
compatible endpoint joins them by filling in a base URL. Anthropic and Google
each have their own.

Everything above this file asks for a prompt and gets back text or parsed
JSON; none of it knows which vendor answered.
"""
import json
import logging
import re

import requests

from odoo import _, api, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

TIMEOUT = 120

# provider -> (label, wire format, default base URL, default model)
#
# The default model is a starting point, not a guarantee: model names move
# faster than this module does, and a key is only good for the models its
# account was granted. The settings screen keeps it editable for that reason.
PROVIDERS = {
    'anthropic': ('Anthropic — Claude', 'anthropic',
                  'https://api.anthropic.com/v1', 'claude-opus-5'),
    'openai': ('OpenAI — GPT', 'openai',
               'https://api.openai.com/v1', 'gpt-4o'),
    'google': ('Google — Gemini', 'google',
               'https://generativelanguage.googleapis.com/v1beta', 'gemini-2.0-flash'),
    'xai': ('xAI — Grok', 'openai',
            'https://api.x.ai/v1', 'grok-2-latest'),
    'qwen': ('Alibaba — Qwen', 'openai',
             'https://dashscope-intl.aliyuncs.com/compatible-mode/v1', 'qwen-plus'),
    'compatible': ('Other (OpenAI-compatible)', 'openai', '', ''),
}

PROVIDER_SELECTION = [(key, spec[0]) for key, spec in PROVIDERS.items()]


class EtpLlm(models.AbstractModel):
    """The model call itself. Stateless: configuration comes from settings."""
    _name = 'etp.llm'
    _description = 'LLM Gateway'

    # ------------------------------------------------------------------
    # configuration
    # ------------------------------------------------------------------
    @api.model
    def _config(self):
        param = self.env['ir.config_parameter'].sudo()
        provider = param.get_param('etp_recruitment_ai.provider') or 'anthropic'
        spec = PROVIDERS.get(provider) or PROVIDERS['anthropic']
        return {
            'provider': provider,
            'wire': spec[1],
            'base_url': (param.get_param('etp_recruitment_ai.base_url') or spec[2]).rstrip('/'),
            'model': param.get_param('etp_recruitment_ai.model') or spec[3],
            'api_key': param.get_param('etp_recruitment_ai.api_key') or '',
            'max_tokens': int(param.get_param('etp_recruitment_ai.max_tokens') or 4096),
        }

    @api.model
    def _is_enabled(self):
        """AI is on only when someone switched it on *and* left a key behind.

        Both halves matter: a flag with no key puts buttons on forms that can
        only fail, and a key with the flag off is a workspace that has not
        opted in.
        """
        param = self.env['ir.config_parameter'].sudo()
        enabled = (param.get_param('etp_recruitment_ai.enabled') or '').lower() not in (
            '', '0', 'false')
        return enabled and bool(param.get_param('etp_recruitment_ai.api_key'))

    @api.model
    def _assert_ready(self):
        if not self._is_enabled():
            raise UserError(_(
                "AI is not configured. Turn it on and add an API key in "
                "Settings → Assessment → AI."))

    # ------------------------------------------------------------------
    # the call
    # ------------------------------------------------------------------
    @api.model
    def chat(self, system, user, as_json=False):
        """Ask the configured model one question.

        `as_json=True` asks for JSON and returns it parsed. Models wrap JSON in
        prose or a code fence often enough that the answer is always salvaged
        rather than trusted, which is what _loads below is for.
        """
        self._assert_ready()
        cfg = self._config()
        if not cfg['base_url']:
            raise UserError(_("Set the API base URL for this provider first."))
        if not cfg['model']:
            raise UserError(_("Set the model name for this provider first."))

        if as_json:
            system = (system or '') + (
                "\n\nReply with a single JSON object and nothing else. "
                "No prose, no explanation, no markdown code fence.")

        handler = getattr(self, '_call_%s' % cfg['wire'])
        text = handler(cfg, system, user)
        return self._loads(text) if as_json else text

    # ------------------------------------------------------------------
    # wire formats
    # ------------------------------------------------------------------
    def _call_openai(self, cfg, system, user):
        """OpenAI chat completions — also xAI, Qwen and anything compatible."""
        payload = {
            'model': cfg['model'],
            'max_tokens': cfg['max_tokens'],
            'messages': [
                {'role': 'system', 'content': system},
                {'role': 'user', 'content': user},
            ],
        }
        data = self._post(
            '%s/chat/completions' % cfg['base_url'], payload,
            {'Authorization': 'Bearer %s' % cfg['api_key']})
        try:
            return data['choices'][0]['message']['content'] or ''
        except (KeyError, IndexError, TypeError):
            raise UserError(self._unreadable(data))

    def _call_anthropic(self, cfg, system, user):
        """Anthropic messages.

        Two things differ from the OpenAI shape and both bite: the system
        prompt is its own top-level field rather than a message, and the reply
        is a list of content blocks rather than a single string.

        `temperature` is deliberately absent. Current Claude models reject it
        outright, so a gateway that sends one "harmless" sampling parameter to
        every vendor would fail every Anthropic call.
        """
        payload = {
            'model': cfg['model'],
            'max_tokens': cfg['max_tokens'],
            'system': system,
            'messages': [{'role': 'user', 'content': user}],
        }
        data = self._post('%s/messages' % cfg['base_url'], payload, {
            'x-api-key': cfg['api_key'],
            'anthropic-version': '2023-06-01',
        })
        # A declined request is a normal 200 with an empty or partial body, so
        # it has to be read off stop_reason rather than caught as an error.
        if data.get('stop_reason') == 'refusal':
            raise UserError(_(
                "The model declined this request. Rewording the screening "
                "prompt usually clears it."))
        parts = [b.get('text', '') for b in (data.get('content') or [])
                 if b.get('type') == 'text']
        if not parts:
            raise UserError(self._unreadable(data))
        return ''.join(parts)

    def _call_google(self, cfg, system, user):
        """Gemini generateContent: key on the query string, parts everywhere."""
        url = '%s/models/%s:generateContent?key=%s' % (
            cfg['base_url'], cfg['model'], cfg['api_key'])
        payload = {
            'systemInstruction': {'parts': [{'text': system}]},
            'contents': [{'role': 'user', 'parts': [{'text': user}]}],
            'generationConfig': {'maxOutputTokens': cfg['max_tokens']},
        }
        data = self._post(url, payload, {})
        try:
            return ''.join(p.get('text', '')
                           for p in data['candidates'][0]['content']['parts'])
        except (KeyError, IndexError, TypeError):
            raise UserError(self._unreadable(data))

    # ------------------------------------------------------------------
    # plumbing
    # ------------------------------------------------------------------
    def _post(self, url, payload, headers):
        headers = dict(headers, **{'content-type': 'application/json'})
        try:
            response = requests.post(url, json=payload, headers=headers, timeout=TIMEOUT)
        except requests.RequestException as exc:
            _logger.warning("etp_recruitment_ai: request failed: %s", exc)
            raise UserError(_(
                "Could not reach the AI provider. Check the server's outbound "
                "connection and the base URL.")) from exc

        if response.status_code >= 400:
            _logger.warning("etp_recruitment_ai: %s returned %s: %s",
                            url, response.status_code, response.text[:500])
            raise UserError(_(
                "The AI provider refused the request (HTTP %(code)s): %(body)s",
                code=response.status_code, body=response.text[:300]))
        try:
            return response.json()
        except ValueError:
            raise UserError(_("The AI provider did not return JSON."))

    @staticmethod
    def _unreadable(data):
        return _("The AI provider returned something this module could not "
                 "read: %(body)s", body=json.dumps(data)[:300])

    @staticmethod
    def _loads(text):
        """Parse JSON out of a reply that may be wrapped in prose or a fence."""
        text = (text or '').strip()
        fence = re.search(r'```(?:json)?\s*(.+?)```', text, re.S)
        if fence:
            text = fence.group(1).strip()
        try:
            return json.loads(text)
        except ValueError:
            pass
        # Last resort: the outermost braces. Models that add a sentence either
        # side of the object are common enough to be worth rescuing.
        start, end = text.find('{'), text.rfind('}')
        if start != -1 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except ValueError:
                pass
        raise UserError(_(
            "The model did not return usable JSON. What it said was:\n\n%(body)s",
            body=text[:500]))
