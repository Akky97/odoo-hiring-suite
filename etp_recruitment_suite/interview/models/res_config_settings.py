from odoo import api, fields, models

PARAM_AUTO_ADVANCE = 'etp_recruitment_interview.auto_advance_on_pass'
PARAM_AUTO_REFUSE = 'etp_recruitment_interview.auto_refuse_on_fail'
PARAM_REFUSE_REASON = 'etp_recruitment_interview.refuse_reason_id'


def get_bool_param(env, key, default=True):
    raw = env['ir.config_parameter'].sudo().get_param(key)
    if raw is None or raw is False or raw == '':
        return default
    return str(raw).lower() not in ('0', 'false')


class ResConfigSettings(models.TransientModel):
    """Interview settings, inside Recruitment's own settings page.

    Including the Google credentials: they belong to the company, but the person
    who needs to set them is the one configuring recruitment, and sending them
    to a separate company form to do it is how they end up unset.
    """
    _inherit = 'res.config.settings'

    interview_auto_advance = fields.Boolean(
        string="Advance on Pass", default=True, config_parameter=PARAM_AUTO_ADVANCE,
        help="Move the candidate to the next recruitment stage when a round is passed.")
    interview_auto_refuse = fields.Boolean(
        string="Refuse on Fail", default=True, config_parameter=PARAM_AUTO_REFUSE,
        help="Refuse the application when a round is failed — with a reason, archived, "
             "and reversible, exactly as the Refuse button does.")
    interview_refuse_reason_id = fields.Many2one(
        'hr.applicant.refuse.reason', string="Refusal Reason",
        config_parameter=PARAM_REFUSE_REASON)
    interview_stage_id = fields.Many2one(
        'hr.recruitment.stage', string="Interview Stage",
        compute='_compute_interview_stage_id', inverse='_inverse_interview_stage_id',
        help="The pipeline column whose candidates appear in the scheduler.")

    # Company credentials, surfaced here rather than only on the company form.
    google_meet_client_id = fields.Char(related='company_id.google_meet_client_id', readonly=False)
    google_meet_client_secret = fields.Char(
        related='company_id.google_meet_client_secret', readonly=False)
    google_meet_redirect_uri = fields.Char(
        related='company_id.google_meet_redirect_uri', readonly=False)
    google_meet_authorization_code = fields.Char(
        related='company_id.google_meet_authorization_code', readonly=False)
    # Editable: tokens are often minted outside Odoo, and pasting a refresh
    # token is a legitimate way to connect. Auto-refresh writes back into these
    # same fields, so what is on screen is always what is in use.
    google_meet_access_token = fields.Char(
        related='company_id.google_meet_access_token', readonly=False)
    google_meet_refresh_token = fields.Char(
        related='company_id.google_meet_refresh_token', readonly=False)
    google_meet_access_token_expiry = fields.Datetime(
        related='company_id.google_meet_access_token_expiry', readonly=False)
    google_meet_connection_state = fields.Selection(
        related='company_id.google_meet_connection_state')

    @api.depends()
    def _compute_interview_stage_id(self):
        stage = self.env['hr.recruitment.stage'].search(
            [('is_interview_stage', '=', True)], limit=1)
        for setting in self:
            setting.interview_stage_id = stage

    def _inverse_interview_stage_id(self):
        for setting in self:
            current = self.env['hr.recruitment.stage'].search(
                [('is_interview_stage', '=', True)])
            (current - setting.interview_stage_id).write({'is_interview_stage': False})
            if setting.interview_stage_id:
                setting.interview_stage_id.is_interview_stage = True

    @api.model
    def get_values(self):
        values = super().get_values()
        values['interview_auto_advance'] = get_bool_param(self.env, PARAM_AUTO_ADVANCE)
        values['interview_auto_refuse'] = get_bool_param(self.env, PARAM_AUTO_REFUSE)
        return values

    def action_google_meet_authorize(self):
        return self.company_id.action_google_meet_authorize()

    def action_google_meet_exchange_code(self):
        return self.company_id.action_google_meet_exchange_code()

    def action_google_meet_refresh_token(self):
        return self.company_id.action_google_meet_refresh_token()
