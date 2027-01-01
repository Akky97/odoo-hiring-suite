import logging

from odoo import _, fields, http
from odoo.http import request

_logger = logging.getLogger(__name__)


class AssessmentPortal(http.Controller):
    """The candidate's side of an assessment.

    Public routes, authenticated by the emailed token alone — a candidate has no
    Odoo login and should not need one to sit a test. Every route resolves the
    token through _find_by_token, which refuses tokens minted for a different
    database, and nothing here trusts an id from the URL.
    """

    def _resolve(self, token):
        """(assessment, error_template_values). Exactly one is meaningful."""
        assessment = request.env['etp.assessment'].sudo()._find_by_token(token)
        if not assessment:
            return None, {'reason': 'unknown'}
        if assessment.submitted_on:
            return None, {'reason': 'submitted', 'assessment': assessment}
        if not assessment.token_expires_on or assessment.token_expires_on <= fields.Datetime.now():
            return None, {'reason': 'expired', 'assessment': assessment}
        return assessment, None

    @http.route('/assessment/<string:token>', type='http', auth='public', website=False)
    def assessment_landing(self, token, **kwargs):
        assessment, error = self._resolve(token)
        if error:
            return request.render(
                'etp_recruitment_suite.portal_assessment_unavailable', error)
        return request.render('etp_recruitment_suite.portal_assessment_intro', {
            'assessment': assessment,
            'template': assessment.template_id,
            'token': token,
            'page_title': assessment.template_id.name,
        })

    @http.route('/assessment/<string:token>/start', type='http', auth='public',
                methods=['POST'], csrf=True)
    def assessment_start(self, token, **kwargs):
        assessment, error = self._resolve(token)
        if error:
            return request.render(
                'etp_recruitment_suite.portal_assessment_unavailable', error)
        if not assessment.started_on:
            assessment.action_start()
        return request.redirect(f'/assessment/{token}/questions')

    @http.route('/assessment/<string:token>/questions', type='http', auth='public')
    def assessment_questions(self, token, **kwargs):
        assessment, error = self._resolve(token)
        if error:
            return request.render(
                'etp_recruitment_suite.portal_assessment_unavailable', error)
        if not assessment.started_on:
            return request.redirect(f'/assessment/{token}')
        return request.render('etp_recruitment_suite.portal_assessment_questions', {
            'assessment': assessment,
            'answers': assessment.answer_ids.sorted(key=lambda a: (a.sequence, a.id)),
            'token': token,
            'page_title': assessment.template_id.name,
        })

    @http.route('/assessment/<string:token>/submit', type='http', auth='public',
                methods=['POST'], csrf=True)
    def assessment_submit(self, token, **post):
        assessment, error = self._resolve(token)
        if error:
            return request.render(
                'etp_recruitment_suite.portal_assessment_unavailable', error)

        for answer in assessment.answer_ids:
            if answer.is_objective:
                # Checkboxes arrive as repeated keys; radios as one.
                chosen = request.httprequest.form.getlist(f'q{answer.id}')
                option_ids = [
                    int(value) for value in chosen
                    if value.isdigit() and int(value) in answer.question_id.option_ids.ids
                ]
                answer.sudo().selected_option_ids = [fields.Command.set(option_ids)]
            else:
                answer.sudo().text_answer = post.get(f'q{answer.id}') or False

        assessment.action_submit()
        # The link is spent: it must not reopen a submitted attempt.
        assessment.sudo().write({'token_expires_on': fields.Datetime.now()})
        return request.render('etp_recruitment_suite.portal_assessment_done', {
            'assessment': assessment,
        })
