import logging
from datetime import timedelta

import requests

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

TIMEOUT = 20
AUTH_URL = 'https://accounts.google.com/o/oauth2/v2/auth'
TOKEN_URL = 'https://oauth2.googleapis.com/token'

# Calendar only. Creating a meeting does not need access to anyone's Drive, and
# asking for a scope you do not use is a scope you have to justify later.
SCOPES = ' '.join([
    'https://www.googleapis.com/auth/calendar',
    'https://www.googleapis.com/auth/calendar.events',
])


class ResCompany(models.Model):
    _inherit = 'res.company'

    google_meet_client_id = fields.Char(
        "Client ID", groups='base.group_system',
        help="From the Google Cloud console, OAuth 2.0 Client IDs.")
    google_meet_client_secret = fields.Char(
        "Client Secret", groups='base.group_system')
    google_meet_redirect_uri = fields.Char(
        "Authorized Redirect URI", groups='base.group_system',
        help="Must match one of the redirect URIs registered on the Google client exactly.")
    google_meet_authorization_code = fields.Char(
        "Authorization Code", groups='base.group_system', copy=False,
        help="Paste the code Google returns after you authorise, then exchange it for tokens.")
    google_meet_access_token = fields.Char(
        "Access Token", groups='base.group_system', copy=False,
        help="Short-lived token used on every Meet call. Paste one here to connect without "
             "running the authorisation flow; it is replaced automatically once it expires.")
    google_meet_access_token_expiry = fields.Datetime(
        "Token Expires", groups='base.group_system', copy=False,
        help="When the access token stops working. Left empty, the token is tried as-is and "
             "refreshed if Google rejects it.")
    google_meet_refresh_token = fields.Char(
        "Refresh Token", groups='base.group_system', copy=False,
        help="Long-lived token used to mint a new access token. This is the one worth keeping: "
             "with it, the access token looks after itself.")
    google_meet_connection_state = fields.Selection(
        [('disconnected', 'Not connected'),
         ('token_only', 'Access token only'),
         ('connected', 'Connected')],
        compute='_compute_google_meet_connection_state', groups='base.group_system',
        string="Google Meet")

    @api.depends('google_meet_access_token', 'google_meet_refresh_token')
    def _compute_google_meet_connection_state(self):
        """What a human needs to know: can this company create a meeting or not.

        A refresh token is what makes the connection durable — an access token on
        its own works until it expires and then cannot be renewed.
        """
        for company in self:
            if company.google_meet_refresh_token:
                company.google_meet_connection_state = 'connected'
            elif company.google_meet_access_token:
                company.google_meet_connection_state = 'token_only'
            else:
                company.google_meet_connection_state = 'disconnected'

    def action_google_meet_authorize(self):
        """Send the administrator to Google's consent screen.

        `prompt=consent` with `access_type=offline` is what makes Google hand
        back a refresh token; without both, re-authorising yields an access
        token that expires in an hour and nothing to renew it with.
        """
        self.ensure_one()
        if not self.google_meet_client_id:
            raise UserError(_("Set the Google client ID first."))
        if not self.google_meet_redirect_uri:
            raise UserError(_("Set the authorised redirect URI first."))
        params = (
            f"?response_type=code&access_type=offline&prompt=consent"
            f"&client_id={self.google_meet_client_id}"
            f"&redirect_uri={self.google_meet_redirect_uri}"
            f"&scope={SCOPES.replace(' ', '+')}"
        )
        return {'type': 'ir.actions.act_url', 'url': AUTH_URL + params, 'target': 'new'}

    def action_google_meet_exchange_code(self):
        """Trade the pasted authorisation code for an access and refresh token."""
        self.ensure_one()
        self._assert_client_configured()
        if not self.google_meet_authorization_code:
            raise UserError(_("Paste the authorisation code Google gave you first."))
        payload = {
            'code': self.google_meet_authorization_code,
            'client_id': self.google_meet_client_id,
            'client_secret': self.google_meet_client_secret,
            'redirect_uri': self.google_meet_redirect_uri,
            'grant_type': 'authorization_code',
        }
        self._store_token_response(payload, _("exchange the authorisation code"))
        # Single-use: keeping it around invites a second, failing exchange.
        self.google_meet_authorization_code = False
        return True

    def action_google_meet_refresh_token(self):
        self.ensure_one()
        self._assert_client_configured()
        if not self.google_meet_refresh_token:
            raise UserError(_(
                "No refresh token stored. Authorise Google Meet again — and make sure you accept "
                "the consent screen rather than skipping it."))
        payload = {
            'client_id': self.google_meet_client_id,
            'client_secret': self.google_meet_client_secret,
            'refresh_token': self.google_meet_refresh_token,
            'grant_type': 'refresh_token',
        }
        self._store_token_response(payload, _("refresh the access token"))
        return True

    def _assert_client_configured(self):
        self.ensure_one()
        missing = [
            label for label, value in (
                (_("client ID"), self.google_meet_client_id),
                (_("client secret"), self.google_meet_client_secret),
                (_("redirect URI"), self.google_meet_redirect_uri),
            ) if not value
        ]
        if missing:
            raise UserError(_(
                "Google Meet is not configured yet — missing the %(missing)s.",
                missing=', '.join(missing)))

    def _store_token_response(self, payload, what):
        self.ensure_one()
        try:
            response = requests.post(
                TOKEN_URL, data=payload,
                headers={'content-type': 'application/x-www-form-urlencoded'},
                timeout=TIMEOUT)
        except requests.RequestException as exc:
            _logger.warning("Google Meet: could not reach Google to %s: %s", what, exc)
            raise UserError(_(
                "Could not reach Google to %(what)s. Check the server's outbound connection and "
                "try again.", what=what)) from exc

        data = response.json() if response.content else {}
        token = data.get('access_token')
        if not token:
            _logger.warning(
                "Google Meet: failed to %s for company %s (status=%s): %s",
                what, self.id, response.status_code, response.text)
            raise UserError(_(
                "Google refused to %(what)s: %(error)s. Re-authorise Google Meet.",
                what=what, error=data.get('error_description') or data.get('error') or response.text[:200]))

        vals = {'google_meet_access_token': token}
        if data.get('expires_in'):
            vals['google_meet_access_token_expiry'] = (
                fields.Datetime.now() + timedelta(seconds=int(data['expires_in'])))
        # Google only returns a refresh token on the first consent, so never
        # overwrite a stored one with nothing.
        if data.get('refresh_token'):
            vals['google_meet_refresh_token'] = data['refresh_token']
        self.write(vals)

    def _google_meet_valid_token(self):
        """A usable access token, minted or renewed as needed.

        Refreshing writes the new token and its expiry straight back onto the
        company, which is what the settings screen reads — so the stored values
        stay current without anyone touching them.
        """
        self.ensure_one()
        company = self.sudo()
        has_refresh = bool(company.google_meet_refresh_token)

        # A refresh token on its own is enough to start: mint an access token
        # from it rather than demanding someone paste one too.
        if not company.google_meet_access_token:
            if not has_refresh:
                raise UserError(_(
                    "Google Meet is not connected for %(company)s. Add a refresh token in "
                    "Recruitment settings, or run the authorisation flow.", company=self.name))
            company.action_google_meet_refresh_token()
            return company.google_meet_access_token

        expiry = company.google_meet_access_token_expiry
        # One minute of slack: a token that expires mid-request is a failed request.
        if expiry and expiry <= fields.Datetime.now() + timedelta(minutes=1):
            if not has_refresh:
                raise UserError(_(
                    "The Google access token for %(company)s expired on %(when)s and there is "
                    "no refresh token to renew it with. Paste a new token, or reconnect.",
                    company=self.name, when=expiry))
            company.action_google_meet_refresh_token()
        return company.google_meet_access_token
