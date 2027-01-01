from odoo import _, api, fields, models
from odoo.exceptions import UserError


class Assessment(models.Model):
    """Ties an attempt back to the selection stage it settles.

    The assessment module knows nothing about stages — that is what lets it run
    on a stock recruitment install. The link lives here, along with the override
    that turns a published result into a cleared or failed stage.
    """
    _inherit = 'etp.assessment'

    progress_id = fields.Many2one(
        'hr.applicant.stage.progress', string="Stage", ondelete='set null', index=True,
        help="The selection stage this attempt settles.")

    def _is_externally_driven(self):
        """An attempt belonging to a selection step is driven by that step.

        Without this both would move the candidate — the engine advancing the
        core pipeline column while this module advances its own steps — and the
        candidate would end up in two places at once.
        """
        self.ensure_one()
        return bool(self.progress_id) or super()._is_externally_driven()

    def _on_result_resolved(self):
        res = super()._on_result_resolved()
        for assessment in self:
            progress = assessment.progress_id
            if not progress or progress.state in ('cleared', 'failed'):
                continue
            progress.score = assessment.percentage
            if assessment.result_state == 'passed':
                progress.action_clear()
            elif assessment.result_state == 'failed':
                progress.action_fail()
        return res


class HrApplicant(models.Model):
    """The selection process hands out the paper, so the engine must not.

    The engine assigns when the applicant reaches the assessment pipeline
    column; this module assigns when the Assessment step opens — and opening
    the step is what moves them into that column. Left alone, both fire and the
    candidate's single attempt is consumed twice.
    """
    _inherit = 'hr.applicant'

    def _assessment_assignment_is_external(self):
        self.ensure_one()
        return bool(self.stage_progress_ids) or super()._assessment_assignment_is_external()


class HrApplicantStageProgress(models.Model):
    _inherit = 'hr.applicant.stage.progress'

    assessment_ids = fields.One2many('etp.assessment', 'progress_id', string="Assessments")
    assessment_count = fields.Integer(compute='_compute_assessment_count')
    assessment_template_id = fields.Many2one(
        related='selection_stage_id.assessment_template_id', string="Question Paper")

    @api.depends('assessment_ids')
    def _compute_assessment_count(self):
        for progress in self:
            progress.assessment_count = len(progress.assessment_ids)

    def action_start(self):
        """Hand out the configured paper when an assessment step opens."""
        res = super().action_start()
        for progress in self:
            stage = progress.selection_stage_id
            if (stage.stage_type == 'assessment' and stage.assessment_template_id
                    and stage.assessment_auto_assign and not progress.assessment_ids):
                self.env['etp.assessment'].assign_to_applicant(
                    progress.applicant_id, stage.assessment_template_id,
                    progress_id=progress.id)
        return res

    def action_assign_assessment(self):
        self.ensure_one()
        stage = self.selection_stage_id
        if not stage.assessment_template_id:
            raise UserError(_(
                "No question paper is configured on '%(stage)s'.", stage=stage.name))
        assessment = self.env['etp.assessment'].assign_to_applicant(
            self.applicant_id, stage.assessment_template_id, progress_id=self.id)
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'etp.assessment',
            'res_id': assessment.id,
            'view_mode': 'form',
        }

    def action_view_assessments(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _("Assessments"),
            'res_model': 'etp.assessment',
            'view_mode': 'list,form',
            'domain': [('progress_id', '=', self.id)],
        }
