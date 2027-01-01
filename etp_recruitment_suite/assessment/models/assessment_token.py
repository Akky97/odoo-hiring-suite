import base64
import binascii
import logging
import secrets
from datetime import timedelta

from odoo import _, fields, models
from odoo.exceptions import UserError

from .res_config_settings import PARAM_TOKEN_HOURS, DEFAULT_TOKEN_HOURS, get_int_param

_logger = logging.getLogger(__name__)

# The token is two parts joined by a dot: the database name, and a secret.
#
#   <urlsafe-b64(db_name)>.<secret>
#
# Carrying the database lets whatever sits in front of Odoo — a router, a
# reverse proxy, a shared assessment host — tell which database a link belongs
# to before it has a session, which matters on a multi-tenant install where a
# candidate's link is the only thing identifying the tenant. The database half
# is encoding, not protection: all the security is in the secret, which is
# compared against the stored value on exactly one record.
TOKEN_SEPARATOR = '.'
SECRET_BYTES = 32


def encode_db(db_name):
    return base64.urlsafe_b64encode(db_name.encode()).decode().rstrip('=')


def decode_db(encoded):
    """Database name out of a token prefix, or None if it is not one of ours."""
    try:
        padded = encoded + '=' * (-len(encoded) % 4)
        return base64.urlsafe_b64decode(padded.encode()).decode()
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None


def split_token(token):
    """(database, secret) from a token, or (None, None) if it is malformed."""
    if not token or TOKEN_SEPARATOR not in token:
        return None, None
    encoded, _sep, secret = token.partition(TOKEN_SEPARATOR)
    return decode_db(encoded), secret


class Assessment(models.Model):
    _inherit = 'etp.assessment'

    access_token = fields.Char(
        copy=False, readonly=True, index=True, groups='hr_recruitment.group_hr_recruitment_user',
        help="Secret half of the candidate's assessment link.")
    token_expires_on = fields.Datetime(
        copy=False, readonly=True,
        help="After this the link stops working and has to be reissued.")
    token_sent_on = fields.Datetime(copy=False, readonly=True)
    token_is_valid = fields.Boolean(compute='_compute_token_is_valid')
    assessment_url = fields.Char(compute='_compute_assessment_url')

    def _compute_token_is_valid(self):
        now = fields.Datetime.now()
        for assessment in self:
            assessment.token_is_valid = bool(
                assessment.sudo().access_token
                and assessment.token_expires_on
                and assessment.token_expires_on > now
                and not assessment.submitted_on)

    def _compute_assessment_url(self):
        base = self.env['ir.config_parameter'].sudo().get_param('web.base.url')
        for assessment in self:
            token = assessment.sudo().access_token
            assessment.assessment_url = (
                f"{base}/assessment/{token}" if token else False)

    def _token_valid_hours(self):
        return get_int_param(self.env, PARAM_TOKEN_HOURS, DEFAULT_TOKEN_HOURS)

    def _issue_token(self):
        """Mint a fresh link. Reissuing invalidates whatever was sent before."""
        hours = self._token_valid_hours()
        for assessment in self:
            assessment.sudo().write({
                'access_token': '%s%s%s' % (
                    encode_db(self.env.cr.dbname),
                    TOKEN_SEPARATOR,
                    secrets.token_urlsafe(SECRET_BYTES),
                ),
                'token_expires_on': fields.Datetime.now() + timedelta(hours=hours),
                'token_sent_on': fields.Datetime.now(),
            })
        return True

    def action_send_assessment_link(self):
        """Issue a link and email it to the candidate."""
        template = self.env.ref(
            'etp_recruitment_suite.mail_template_assessment_invite',
            raise_if_not_found=False)
        for assessment in self:
            email = assessment.applicant_id.email_from
            if not email:
                raise UserError(_(
                    "%(who)s has no email address, so the assessment link cannot be sent.",
                    who=assessment.applicant_id.partner_name or _("This candidate")))
            assessment._issue_token()
            if template:
                template.send_mail(assessment.id, force_send=True)
            assessment.message_post(body=_(
                "Assessment link sent to %(email)s. It expires on %(expiry)s.",
                email=email, expiry=assessment.token_expires_on))
        return True

    def action_resend_assessment_link(self):
        """Same thing, named for what it means when a link has lapsed."""
        return self.action_send_assessment_link()

    @classmethod
    def _token_database(cls, token):
        """Database a token belongs to — readable without a session."""
        return split_token(token)[0]

    def _find_by_token(self, token):
        """The assessment a token addresses, or an empty recordset.

        Deliberately strict: a token for another database is refused here rather
        than being allowed to match a local record by coincidence.
        """
        database, secret = split_token(token)
        if not secret or database != self.env.cr.dbname:
            if database and database != self.env.cr.dbname:
                _logger.info(
                    "Assessment token presented for database %r on %r",
                    database, self.env.cr.dbname)
            return self.browse()
        return self.sudo().search([('access_token', '=', token)], limit=1)
