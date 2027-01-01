from odoo import _, api, fields, models


class InterviewSchedule(models.Model):
    """Ties a sitting back to the selection stage, and chains the rounds.

    The interview module schedules and evaluates; it does not know a position
    has an ordered set of rounds behind one step. That belongs here, because the
    step is this module's idea.
    """
    _inherit = 'etp.interview.schedule'

    progress_id = fields.Many2one(
        'hr.applicant.stage.progress', string="Stage", ondelete='set null', index=True)

    def _is_externally_driven(self):
        """A sitting belonging to a selection step is driven by that step.

        Without this the engine would advance the core pipeline column while
        this module advances its own steps, putting the candidate in two places.
        """
        self.ensure_one()
        return bool(self.progress_id) or super()._is_externally_driven()

    def _on_round_completed(self):
        """Advance the chain, and settle the step only at the end of it.

        Driven by the panel's explicit outcome rather than inferred from the
        score: a strong candidate can still need another round, and the panel
        saying so should not be overruled by arithmetic.

        A position can have three rounds under one Interview step, so passing
        round one opens round two. The step clears when the last round passes,
        and fails the moment any round does.
        """
        res = super()._on_round_completed()
        for schedule in self:
            progress = schedule.progress_id
            if not progress or progress.state in ('cleared', 'failed'):
                continue
            progress.score = schedule.round_score
            if schedule.outcome == 'fail':
                progress.action_fail()
                continue
            following = progress._next_interview_round(schedule.round_id)
            if following:
                progress._open_interview_round(following)
                progress.applicant_id.message_post(body=_(
                    "Cleared <b>%(done)s</b>. Next up: <b>%(next)s</b>.",
                    done=schedule.round_id.name, next=following.name))
            elif schedule.outcome == 'next_round':
                # Another round was asked for but the position has none left.
                progress.applicant_id.message_post(body=_(
                    "<b>%(done)s</b> asked for another round, but it is the last one "
                    "configured for this position. The step is waiting on a decision.",
                    done=schedule.round_id.name))
            else:
                progress.action_clear()
        return res


class HrApplicantStageProgress(models.Model):
    _inherit = 'hr.applicant.stage.progress'

    interview_schedule_ids = fields.One2many(
        'etp.interview.schedule', 'progress_id', string="Interviews")
    interview_count = fields.Integer(compute='_compute_interview_count')
    interview_done_count = fields.Integer(compute='_compute_interview_count')

    @api.depends('interview_schedule_ids.state')
    def _compute_interview_count(self):
        for progress in self:
            schedules = progress.interview_schedule_ids
            progress.interview_count = len(schedules)
            progress.interview_done_count = len(
                schedules.filtered(lambda s: s.state == 'done'))

    def action_start(self):
        """Open the first round when the Interview step opens."""
        res = super().action_start()
        for progress in self:
            if progress.selection_stage_id.stage_type != 'interview':
                continue
            if progress.interview_schedule_ids:
                continue
            rounds = progress.selection_stage_id._interview_rounds_in_order()
            if rounds:
                progress._open_interview_round(rounds[0])
        return res

    def _open_interview_round(self, round_):
        """Create the sitting, left in draft until a date is agreed with a human."""
        self.ensure_one()
        return self.env['etp.interview.schedule'].create({
            'applicant_id': self.applicant_id.id,
            'round_id': round_.id,
            'progress_id': self.id,
            'coordinator_id': round_.coordinator_id.id or self.env.uid,
            'interviewer_ids': [fields.Command.set(round_._all_interviewers().ids)],
        })

    def _next_interview_round(self, after_round):
        """The round that follows, or an empty recordset at the end of the panel."""
        self.ensure_one()
        rounds = self.selection_stage_id._interview_rounds_in_order()
        return rounds.filtered(
            lambda r: (r.sequence, r.id) > (after_round.sequence, after_round.id))[:1]

    def action_view_interviews(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _("Interviews"),
            'res_model': 'etp.interview.schedule',
            'view_mode': 'tree,form',
            'domain': [('progress_id', '=', self.id)],
            'context': {
                'default_applicant_id': self.applicant_id.id,
                'default_progress_id': self.id,
            },
        }
