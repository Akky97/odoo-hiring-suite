from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .hr_job_selection_stage import FIXED_STAGES


class HrJob(models.Model):
    _inherit = 'hr.job'

    selection_stage_ids = fields.One2many(
        'hr.job.selection.stage', 'job_id', string="Selection Stages", copy=True)
    selection_stage_count = fields.Integer(compute='_compute_selection_counts')
    enabled_stage_count = fields.Integer(compute='_compute_selection_counts')
    mandatory_stage_count = fields.Integer(compute='_compute_selection_counts')

    @api.depends('selection_stage_ids', 'selection_stage_ids.is_mandatory',
                 'selection_stage_ids.is_enabled')
    def _compute_selection_counts(self):
        for job in self:
            stages = job.selection_stage_ids
            enabled = stages.filtered('is_enabled')
            job.selection_stage_count = len(stages)
            job.enabled_stage_count = len(enabled)
            job.mandatory_stage_count = len(enabled.filtered('is_mandatory'))

    # ------------------------------------------------------------------
    # The fixed selection process
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        jobs = super().create(vals_list)
        jobs._sync_fixed_stages()
        return jobs

    def _sync_fixed_stages(self):
        """Give every position the full set of steps, enabled per the default.

        Seeded on creation rather than behind a button: the steps are the same
        everywhere, so an empty Selection Process tab would only ever be a
        prompt to press something.
        """
        Stage = self.env['hr.job.selection.stage']
        for job in self:
            present = set(job.selection_stage_ids.mapped('stage_type'))
            missing = [row for row in FIXED_STAGES if row[0] not in present]
            if missing:
                Stage.create([{
                    'job_id': job.id,
                    'stage_type': code,
                    'name': label,
                    'sequence': sequence,
                    'is_enabled': enabled,
                    'is_mandatory': mandatory,
                    'passing_criteria': criteria,
                    'min_passing_score': 50.0 if criteria == 'score' else 0.0,
                } for code, label, sequence, enabled, mandatory, criteria in missing])

    def action_sync_fixed_stages(self):
        """Backfill steps onto positions created before a step existed."""
        self._sync_fixed_stages()
        return True

    @api.model
    def default_get(self, fields_list):
        """Show the steps on a brand-new position, before it is saved.

        web_read covers positions that already exist, but pressing New builds an
        unsaved record — there is nothing to read yet, so the tab came up empty
        and the steps only appeared after a save. Prefilling here means the form
        opens with the process already laid out, which is also the only point at
        which someone would want to switch a step off before saving.
        """
        values = super().default_get(fields_list)
        if 'selection_stage_ids' not in fields_list:
            return values
        Stage = self.env['hr.job.selection.stage']
        lines = []
        for code, _label, sequence, enabled, mandatory, criteria in FIXED_STAGES:
            column = Stage._global_stage_for_type(code)
            if not column:
                # The step's shared column is missing — its engine module is not
                # installed — so there is nothing for the step to run in.
                continue
            lines.append(fields.Command.create({
                'stage_type': code,
                'sequence': sequence,
                'is_enabled': enabled,
                'is_mandatory': mandatory,
                'passing_criteria': criteria,
                'min_passing_score': 50.0 if criteria == 'score' else 0.0,
                'recruitment_stage_id': column.id,
            }))
        if lines:
            values['selection_stage_ids'] = lines
        return values

    def web_read(self, specification):
        """Make sure a position has its steps by the time its form opens.

        Seeding on create covers new positions, but a database can hold ones
        made before this module existed, or before a step was added to the set.
        Rather than leaving those to a button nobody knows to press, the steps
        are filled in when the form that shows them is opened.

        Narrow on purpose: it only fires when the client actually asks for
        selection_stage_ids — which is the Selection Process tab and nothing
        else — and only for positions missing a step, so a normal read of a
        fully-configured position writes nothing.
        """
        if 'selection_stage_ids' in (specification or {}):
            self._ensure_fixed_stages()
        return super().web_read(specification)

    def _ensure_fixed_stages(self):
        """Seed any missing steps, quietly and idempotently."""
        if not self or self.env.context.get('etp_skip_stage_seeding'):
            return
        expected = len(FIXED_STAGES)
        counts = dict(self.env['hr.job.selection.stage']._read_group(
            [('job_id', 'in', self.ids)], ['job_id'], ['__count'],
        ))
        incomplete = self.filtered(lambda job: counts.get(job, 0) < expected)
        if incomplete:
            incomplete.sudo().with_context(
                etp_skip_stage_seeding=True)._sync_fixed_stages()

    def action_open_assessment_paper(self):
        """Open, or start, this position's own question paper.

        Reached from the Selection Process tab because that is where someone
        configuring the Assessment step is already standing; hunting for it
        under a separate Assessments menu is the wrong shape.
        """
        self.ensure_one()
        if 'etp.assessment.template' not in self.env:
            raise UserError(_("The assessment module is not installed."))
        Template = self.env['etp.assessment.template']
        papers = Template.search([('job_id', '=', self.id)])
        action = {
            'type': 'ir.actions.act_window',
            'name': _("Question Papers — %(job)s", job=self.name),
            'res_model': 'etp.assessment.template',
            'context': {
                'default_job_id': self.id,
                'default_name': _("%(job)s — Assessment", job=self.name),
            },
        }
        if len(papers) == 1:
            action.update({'view_mode': 'form', 'res_id': papers.id})
        elif papers:
            action.update({'view_mode': 'tree,form', 'domain': [('job_id', '=', self.id)]})
        else:
            action.update({'view_mode': 'form'})
        return action

    def _selection_stages_in_order(self):
        """Enabled steps, in the order a candidate walks them.

        A disabled step is not merely skipped at runtime — no progress row is
        created for it at all, so nothing downstream has to keep asking whether
        it counts.
        """
        self.ensure_one()
        return self.selection_stage_ids.filtered(
            lambda stage: stage.active and stage.is_enabled
        ).sorted(key=lambda stage: (stage.sequence, stage.id))
