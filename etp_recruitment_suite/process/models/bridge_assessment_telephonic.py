from odoo import _, api, fields, models
from odoo.exceptions import UserError


class TelephonicRoundWizard(models.TransientModel):
    """Teaches the telephonic wizard about assessments.

    Declared here, not in etp_applicant_extension, for the same reason the
    stage link is: the runtime must not depend on the engines that depend on it.
    Uninstall assessments and the telephonic round still works — it just stops
    emailing a test.
    """
    _inherit = 'etp.telephonic.round.wizard'

    assessment_template_id = fields.Many2one(
        'etp.assessment.template', compute='_compute_next_assessment',
        string="Assessment to Send")
    will_send_assessment = fields.Boolean(compute='_compute_next_assessment')
    assessment_link_hours = fields.Integer(
        compute='_compute_next_assessment', string="Link Valid (Hours)")

    @api.depends('applicant_id', 'progress_id')
    def _compute_next_assessment(self):
        for wizard in self:
            following = wizard._next_progress()
            template = (
                following.selection_stage_id.assessment_template_id
                if following and following.stage_type == 'assessment' else False)
            wizard.assessment_template_id = template
            wizard.will_send_assessment = bool(template)
            wizard.assessment_link_hours = (
                self.env['etp.assessment']._token_valid_hours() if template else 0)

    def _before_pass(self):
        """Refuse a pass that cannot deliver what it promises."""
        res = super()._before_pass()
        for wizard in self:
            if not wizard.will_send_assessment:
                continue
            if not wizard.candidate_email:
                raise UserError(_(
                    "%(who)s has no email address, so the assessment link cannot be sent. Add "
                    "one before passing this round.",
                    who=wizard.partner_name or _("This candidate")))
            template = wizard.assessment_template_id
            if template.state != 'published':
                raise UserError(_(
                    "The question paper '%(paper)s' is still %(state)s, so it cannot be sent. Get it "
                    "approved first, or the candidate gets an email with nothing behind it.",
                    paper=template.name,
                    state=dict(template._fields['state'].selection).get(template.state)))
        return res

    def _after_pass(self):
        """Send the link now the next step has created the attempt."""
        action = super()._after_pass()
        self.ensure_one()
        if not self.will_send_assessment:
            return action
        following = self.applicant_id.stage_progress_ids.filtered(
            lambda p: p.stage_type == 'assessment' and p.assessment_ids
        ).sorted(key=lambda p: (p.sequence, p.id))[:1]
        if not following:
            return action
        attempt = following.assessment_ids.sorted('id')[-1]
        attempt.action_send_assessment_link()
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'type': 'success',
                'message': _(
                    "Telephonic round cleared. Assessment link sent to %(email)s — it expires "
                    "%(expiry)s.", email=self.candidate_email, expiry=attempt.token_expires_on),
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }
