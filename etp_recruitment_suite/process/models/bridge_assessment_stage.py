from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class AssessmentTemplate(models.Model):
    """Linking a paper to a position also arms that position's Assessment step.

    The assessment module sets hr.job.assessment_template_id, which is what the
    core recruitment pipeline reads. The selection process reads the step's own
    field instead, so without this the magic button produced a paper that was
    attached to the job and still never reached a candidate.
    """
    _inherit = 'etp.assessment.template'

    def _link_to_job(self):
        res = super()._link_to_job()
        for paper in self:
            if not paper.job_id:
                continue
            step = paper.job_id.selection_stage_ids.filtered(
                lambda s: s.stage_type == 'assessment' and not s.assessment_template_id)
            if step:
                step.assessment_template_id = paper.id
        return res


class HrJobSelectionStage(models.Model):
    """Adds the assessment link to the stage spine.

    Declared here rather than in etp_job_position_extension on purpose: the
    spine must not depend on the engines that depend on it, so each engine
    reaches back and adds its own field.
    """
    _inherit = 'hr.job.selection.stage'

    assessment_template_id = fields.Many2one(
        'etp.assessment.template', string="Question Paper", ondelete='restrict',
        help="The paper a candidate sits at this stage.")
    assessment_auto_assign = fields.Boolean(
        string="Assign Automatically", default=True,
        help="Hand the paper to the candidate as soon as the stage opens.")

    @api.constrains('stage_type', 'assessment_template_id')
    def _check_assessment_template(self):
        for stage in self:
            if stage.assessment_template_id and stage.stage_type != 'assessment':
                raise ValidationError(_(
                    "'%(stage)s' is a %(type)s stage, so it cannot carry a question paper.",
                    stage=stage.name, type=stage.stage_type))
