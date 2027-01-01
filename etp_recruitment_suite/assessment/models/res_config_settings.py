from odoo import api, fields, models

PARAM_TOKEN_HOURS = 'etp_recruitment_assessment.token_valid_hours'
PARAM_AUTO_ADVANCE = 'etp_recruitment_assessment.auto_advance_on_pass'
PARAM_AUTO_REFUSE = 'etp_recruitment_assessment.auto_refuse_on_fail'
PARAM_AUTO_SEND = 'etp_recruitment_assessment.auto_send_link'
PARAM_REFUSE_REASON = 'etp_recruitment_assessment.refuse_reason_id'

DEFAULT_TOKEN_HOURS = 72


def get_bool_param(env, key, default=True):
    """Config parameters are strings; absent means the default, not False."""
    raw = env['ir.config_parameter'].sudo().get_param(key)
    if raw is None or raw is False or raw == '':
        return default
    return str(raw).lower() not in ('0', 'false')


def get_int_param(env, key, default):
    try:
        value = int(env['ir.config_parameter'].sudo().get_param(key, default))
    except (TypeError, ValueError):
        return default
    return value or default


class ResConfigSettings(models.TransientModel):
    """Assessment settings, on their own screen.

    Kept out of the recruitment settings page because the module now stands on
    its own: someone running assessments against stock recruitment should not
    have to hunt through another app's configuration to find them.
    """
    _inherit = 'res.config.settings'

    assessment_token_valid_hours = fields.Integer(
        string="Link Valid For (Hours)",
        default=DEFAULT_TOKEN_HOURS,
        config_parameter=PARAM_TOKEN_HOURS,
        help="How long an emailed assessment link works, counted from when it is sent.")
    assessment_auto_send_link = fields.Boolean(
        string="Email the Link Automatically",
        default=True,
        config_parameter=PARAM_AUTO_SEND,
        help="Send the candidate their link as soon as they reach the assessment stage. "
             "Turn off to send it by hand from the attempt.")
    assessment_auto_advance = fields.Boolean(
        string="Advance on Pass",
        default=True,
        config_parameter=PARAM_AUTO_ADVANCE,
        help="Move the candidate to the next recruitment stage when they pass.")
    assessment_auto_refuse = fields.Boolean(
        string="Refuse on Fail",
        default=True,
        config_parameter=PARAM_AUTO_REFUSE,
        help="Refuse the application when the candidate fails, the same way the Refuse "
             "button does — with a reason, archived, and reversible.")
    assessment_refuse_reason_id = fields.Many2one(
        'hr.applicant.refuse.reason', string="Refusal Reason",
        config_parameter=PARAM_REFUSE_REASON,
        help="Recorded against candidates refused for failing an assessment.")
    assessment_stage_id = fields.Many2one(
        'hr.recruitment.stage', string="Assessment Stage",
        compute='_compute_assessment_stage_id', inverse='_inverse_assessment_stage_id',
        help="The pipeline column that assigns the question paper. Changing this moves the "
             "flag; it does not delete any stage.")

    @api.depends()
    def _compute_assessment_stage_id(self):
        stage = self.env['hr.recruitment.stage'].search(
            [('is_assessment_stage', '=', True)], limit=1)
        for setting in self:
            setting.assessment_stage_id = stage

    def _inverse_assessment_stage_id(self):
        for setting in self:
            current = self.env['hr.recruitment.stage'].search(
                [('is_assessment_stage', '=', True)])
            (current - setting.assessment_stage_id).write({'is_assessment_stage': False})
            if setting.assessment_stage_id:
                setting.assessment_stage_id.is_assessment_stage = True

    @api.model
    def get_values(self):
        values = super().get_values()
        values['assessment_token_valid_hours'] = get_int_param(
            self.env, PARAM_TOKEN_HOURS, DEFAULT_TOKEN_HOURS)
        values['assessment_auto_send_link'] = get_bool_param(self.env, PARAM_AUTO_SEND)
        values['assessment_auto_advance'] = get_bool_param(self.env, PARAM_AUTO_ADVANCE)
        values['assessment_auto_refuse'] = get_bool_param(self.env, PARAM_AUTO_REFUSE)
        return values
