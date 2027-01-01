import logging

import requests

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

TIMEOUT = 20
EVENTS_URL = 'https://www.googleapis.com/calendar/v3/calendars/primary/events'


class CalendarEvent(models.Model):
    _inherit = 'calendar.event'

    is_google_meet = fields.Boolean(
        "Google Meet", default=False, copy=False,
        help="Create a Google Meet link for this event.")
    google_meet_url = fields.Char("Meet Link", readonly=True, copy=False)
    google_meet_code = fields.Char("Meeting Code", readonly=True, copy=False)
    google_event_id = fields.Char("Google Event ID", readonly=True, copy=False)

    def _google_meet_company(self):
        """calendar.event carries no company, so the credentials come from the
        organiser's company, falling back to the active one."""
        self.ensure_one()
        return self.user_id.company_id or self.env.company

    def _google_headers(self):
        self.ensure_one()
        token = self._google_meet_company()._google_meet_valid_token()
        return {'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'}

    def _create_google_meet(self):
        """Create the Google event and attach a Meet conference to it."""
        self.ensure_one()
        if not self.start or not self.stop:
            raise UserError(_("Give the meeting a start and end time before adding a Meet link."))
        payload = {
            'summary': self.name,
            'start': {'dateTime': self.start.isoformat() + 'Z'},
            'end': {'dateTime': self.stop.isoformat() + 'Z'},
            'conferenceData': {
                'createRequest': {
                    'conferenceSolutionKey': {'type': 'hangoutsMeet'},
                    # Must be unique per request or Google returns the previous
                    # conference instead of making a new one.
                    'requestId': f'odoo-meet-{self.id}-{fields.Datetime.now().timestamp()}',
                },
            },
        }
        url = EVENTS_URL + '?conferenceDataVersion=1'
        try:
            response = requests.post(url, headers=self._google_headers(), json=payload, timeout=TIMEOUT)
            if response.status_code == 401:
                # The token died between the expiry check and the call.
                self._google_meet_company().sudo().action_google_meet_refresh_token()
                response = requests.post(
                    url, headers=self._google_headers(), json=payload, timeout=TIMEOUT)
        except requests.RequestException as exc:
            _logger.warning("Google Meet: request failed for event %s: %s", self.id, exc)
            raise UserError(_(
                "Could not reach Google to create the meeting link. The event is saved — add the "
                "link again once the connection is back.")) from exc

        result = response.json() if response.content else {}
        if not result.get('hangoutLink'):
            _logger.warning(
                "Google Meet: no link returned for event %s (status=%s): %s",
                self.id, response.status_code, response.text)
            raise UserError(_(
                "Google did not return a meeting link: %(error)s",
                error=(result.get('error') or {}).get('message') or response.text[:200]))

        self.write({
            'google_event_id': result.get('id'),
            'google_meet_url': result.get('hangoutLink'),
            'google_meet_code': (result.get('conferenceData') or {}).get('conferenceId'),
        })

    def _delete_google_meet(self):
        """Remove the Google event. Best effort: a meeting that is already gone
        from Google must not stop the Odoo record being changed or deleted."""
        for event in self.filtered('google_event_id'):
            try:
                requests.delete(
                    f"{EVENTS_URL}/{event.google_event_id}",
                    headers=event._google_headers(), timeout=TIMEOUT)
            except (requests.RequestException, UserError) as exc:
                _logger.warning(
                    "Google Meet: could not delete google event %s for event %s: %s",
                    event.google_event_id, event.id, exc)

    @api.model_create_multi
    def create(self, vals_list):
        events = super().create(vals_list)
        for event in events.filtered('is_google_meet'):
            event._create_google_meet()
        return events

    def write(self, vals):
        if 'is_google_meet' in vals and not vals['is_google_meet']:
            self._delete_google_meet()
            vals.update({
                'google_meet_url': False,
                'google_meet_code': False,
                'google_event_id': False,
            })
        res = super().write(vals)
        if vals.get('is_google_meet'):
            for event in self.filtered(lambda e: not e.google_event_id):
                event._create_google_meet()
        return res

    def unlink(self):
        self._delete_google_meet()
        return super().unlink()

    def action_add_google_meet(self):
        """Tick Google Meet from the video-call row of the form.

        Writing the flag is what creates the meeting, so this is the same
        action as the checkbox -- offered where someone goes looking for it.
        """
        self.ensure_one()
        self.is_google_meet = True
        return True

    def action_join_google_meet(self):
        self.ensure_one()
        if not self.google_meet_url:
            raise UserError(_("This meeting has no Google Meet link yet."))
        return {'type': 'ir.actions.act_url', 'url': self.google_meet_url, 'target': 'new'}
