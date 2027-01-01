from odoo import fields, models


class HrJobSelectionStage(models.Model):
    """Interview rounds hang off the fixed Interview step.

    No round link on the stage: the step is one of a fixed set, and a position
    can need three rounds. So the step runs every active round the position has,
    in sequence, rather than pointing at one of them.
    """
    _inherit = 'hr.job.selection.stage'

    interview_round_ids = fields.One2many(
        related='job_id.interview_round_ids', string="Interview Rounds")
    interview_round_count = fields.Integer(
        related='job_id.interview_round_count', string="Rounds")

    def _interview_rounds_in_order(self):
        """The rounds a candidate on this step walks, in order."""
        self.ensure_one()
        return self.job_id.interview_round_ids.filtered('active').sorted(
            key=lambda round_: (round_.sequence, round_.id))
