from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    """The Google Meet credentials, shown in Calendar -> Settings.

    The fields themselves live on res.company -- credentials are per company
    and have to outlive a transient settings record. These are related fields
    only, so the company form and this screen can never disagree.
    """
    _inherit = 'res.config.settings'

    google_meet_client_id = fields.Char(
        related='company_id.google_meet_client_id', readonly=False,
        groups='base.group_system')
    google_meet_client_secret = fields.Char(
        related='company_id.google_meet_client_secret', readonly=False,
        groups='base.group_system')
    google_meet_redirect_uri = fields.Char(
        related='company_id.google_meet_redirect_uri', readonly=False,
        groups='base.group_system')
    google_meet_authorization_code = fields.Char(
        related='company_id.google_meet_authorization_code', readonly=False,
        groups='base.group_system')
    google_meet_access_token_expiry = fields.Datetime(
        related='company_id.google_meet_access_token_expiry',
        groups='base.group_system')
    google_meet_refresh_token = fields.Char(
        related='company_id.google_meet_refresh_token',
        groups='base.group_system')
    google_meet_connection_state = fields.Selection(
        related='company_id.google_meet_connection_state',
        groups='base.group_system')

    # The settings form saves before it runs an object button, so by the time
    # these are called the credentials typed above are already on the company.
    def action_google_meet_authorize(self):
        self.ensure_one()
        return self.company_id.action_google_meet_authorize()

    def action_google_meet_exchange_code(self):
        self.ensure_one()
        self.company_id.action_google_meet_exchange_code()
        return self._google_meet_reopen()

    def action_google_meet_refresh_token(self):
        self.ensure_one()
        self.company_id.action_google_meet_refresh_token()
        return self._google_meet_reopen()

    def _google_meet_reopen(self):
        """Reopen Settings on the Calendar tab.

        Exchanging or refreshing writes tokens onto the company behind the
        form's back; without a reload the screen still shows "Not connected".
        Calendar's own action is reused so this stays on whatever tab and
        context it defines.
        """
        return self.env['ir.actions.act_window']._for_xml_id('calendar.calendar_settings_action')
