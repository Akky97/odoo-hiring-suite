from odoo import _, api, fields, models

from .res_config_settings import (
    PARAM_AUTO_ADVANCE, PARAM_AUTO_REFUSE, PARAM_AUTO_SEND, get_bool_param)


class HrApplicant(models.Model):
    """Wires assessments into Odoo's own recruitment pipeline.

    Everything here works against stock hr_recruitment: the candidate moves
    through hr.recruitment.stage, and a failed assessment refuses them exactly
    the way the Refuse button does — reason, archived, refuse date — rather than
    inventing a parallel notion of rejection.
    """
    _inherit = 'hr.applicant'

    assessment_ids = fields.One2many('etp.assessment', 'applicant_id', string="Assessments")
    assessment_count = fields.Integer(compute='_compute_assessment_count')

    @api.depends('assessment_ids')
    def _compute_assessment_count(self):
        for applicant in self:
            applicant.assessment_count = len(applicant.assessment_ids)

    def write(self, vals):
        res = super().write(vals)
        if vals.get('stage_id'):
            self._on_reached_assessment_stage()
        return res

    @api.model_create_multi
    def create(self, vals_list):
        applicants = super().create(vals_list)
        applicants._on_reached_assessment_stage()
        return applicants

    def _assessment_assignment_is_external(self):
        """Whether something else decides when to hand out the paper.

        False here: this module assigns on reaching the assessment stage, which
        is all a stock recruitment install needs. A module running its own
        selection process assigns on its own step instead, and overrides this —
        otherwise both fire and the candidate burns their single attempt twice.
        """
        self.ensure_one()
        return False

    def _on_reached_assessment_stage(self):
        """Assign the position's paper when a candidate lands on the assessment stage."""
        for applicant in self:
            if applicant._assessment_assignment_is_external():
                continue
            if not applicant.stage_id.is_assessment_stage:
                continue
            template = applicant.job_id.assessment_template_id
            if not template or template.state != 'published':
                continue
            if applicant.assessment_ids.filtered(lambda a: a.template_id == template):
                continue
            assessment = self.env['etp.assessment'].assign_to_applicant(applicant, template)
            if get_bool_param(self.env, PARAM_AUTO_SEND) and applicant.email_from:
                assessment.action_send_assessment_link()

    # ------------------------------------------------------------------
    # Pipeline movement
    # ------------------------------------------------------------------
    def _next_recruitment_stage(self):
        """The column after this one, among those this position uses.

        Mirrors the domain hr.applicant.stage_id already carries, so a stage
        restricted to other jobs is never picked.
        """
        self.ensure_one()
        stages = self.env['hr.recruitment.stage'].search([
            '|', ('job_ids', '=', False), ('job_ids', 'in', self.job_id.ids),
        ], order='sequence, id')
        current = self.stage_id
        following = stages.filtered(
            lambda s: (s.sequence, s.id) > (current.sequence, current.id))
        return following[:1]

    def action_advance_stage(self):
        """Move one column along, if there is one."""
        for applicant in self:
            following = applicant._next_recruitment_stage()
            if following:
                applicant.stage_id = following
        return True

    def refuse_for_reason(self, reason, body=None):
        """Refuse exactly as the Refuse button does.

        Core writes refuse_reason_id, archives the record and stamps the date;
        doing the same keeps the applicant visible under the Refused filter and
        reversible by unarchiving, instead of being deleted or left in limbo.
        """
        for applicant in self:
            if body:
                applicant.message_post(body=body)
            applicant.write({
                'refuse_reason_id': reason.id if reason else False,
                'active': False,
                'refuse_date': fields.Datetime.now(),
            })
        return True

    def action_open_assessments(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _("Assessments"),
            'res_model': 'etp.assessment',
            'view_mode': 'list,form',
            'domain': [('applicant_id', '=', self.id)],
            'context': {'default_applicant_id': self.id},
        }
