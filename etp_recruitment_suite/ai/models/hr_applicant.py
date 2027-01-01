"""Resume screening: read the CV attached to an applicant, score it, act on it."""
import base64
import io
import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

# Enough of a CV to judge it; far less than a context window. A 40-page
# portfolio costs tokens without changing the verdict.
MAX_RESUME_CHARS = 20000

VERDICTS = [('pass', 'Pass'), ('fail', 'Fail')]


class HrApplicant(models.Model):
    _inherit = 'hr.applicant'

    ai_enabled = fields.Boolean(compute='_compute_ai_enabled')
    ai_resume_ready = fields.Boolean(
        compute='_compute_ai_resume_ready',
        help="There is a file on this application the model can read.")
    ai_resume_candidate_name = fields.Char(
        compute='_compute_ai_resume_ready',
        help="Which attached file would be read if you pressed Analyse Resume.")

    ai_resume_score = fields.Float(string="Resume Score", readonly=True, copy=False)
    ai_resume_verdict = fields.Selection(
        VERDICTS, string="Resume Verdict", readonly=True, copy=False, tracking=True)
    ai_resume_summary = fields.Text(string="Screening Summary", readonly=True, copy=False)
    ai_resume_strengths = fields.Text(string="Strengths", readonly=True, copy=False)
    ai_resume_gaps = fields.Text(string="Gaps", readonly=True, copy=False)
    ai_resume_screened_on = fields.Datetime(string="Screened On", readonly=True, copy=False)
    ai_resume_file_name = fields.Char(string="Screened File", readonly=True, copy=False)

    def _compute_ai_enabled(self):
        enabled = self.env['etp.llm']._is_enabled()
        for applicant in self:
            applicant.ai_enabled = enabled

    @api.depends('attachment_ids')
    def _compute_ai_resume_ready(self):
        """Whether anything readable is attached, and which file that is.

        Naming the file matters once several are attached: the newest readable
        one is read, and a recruiter who uploaded a cover letter after the CV
        should see that before pressing the button, not afterwards.
        """
        for applicant in self:
            attachment = applicant._ai_resume_attachment()
            applicant.ai_resume_ready = bool(attachment)
            applicant.ai_resume_candidate_name = attachment.name or False

    # ------------------------------------------------------------------
    def _ai_resume_attachment(self):
        """The file to read: the newest one that carries text."""
        self.ensure_one()
        if not self.id:
            return self.env['ir.attachment']
        attachments = self.env['ir.attachment'].sudo().search(
            [('res_model', '=', 'hr.applicant'), ('res_id', '=', self.id)],
            order='id desc')
        readable = attachments.filtered(
            lambda a: (a.name or '').lower().endswith(('.pdf', '.txt', '.md', '.docx')))
        return readable[:1]

    @staticmethod
    def _ai_pdf_text(payload):
        """Text out of a PDF.

        Odoo ships pypdf on newer Pythons and PyPDF2 on older ones, so both are
        tried rather than pinning a dependency this module does not own.
        """
        reader = None
        try:
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(payload))
        except ImportError:
            try:
                from PyPDF2 import PdfReader
                reader = PdfReader(io.BytesIO(payload))
            except ImportError:
                raise UserError(_(
                    "No PDF library is available on this server, so a PDF CV "
                    "cannot be read. Attach the CV as .txt, or install pypdf."))
        return '\n'.join((page.extract_text() or '') for page in reader.pages)

    def _ai_resume_text(self):
        """The CV as plain text, or a clear reason why not."""
        self.ensure_one()
        attachment = self._ai_resume_attachment()
        if not attachment:
            raise UserError(_(
                "Attach the CV to this application first. PDF, text or Word "
                "files can be read."))
        payload = base64.b64decode(attachment.datas or b'')
        if not payload:
            raise UserError(_("That attachment is empty."))

        name = (attachment.name or '').lower()
        if name.endswith('.pdf'):
            text = self._ai_pdf_text(payload)
        elif name.endswith('.docx'):
            # A .docx is a zip of XML; the text lives in word/document.xml.
            # Pulling it out beats depending on python-docx, which Odoo does
            # not ship.
            import re
            import zipfile
            try:
                with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                    xml = archive.read('word/document.xml').decode('utf-8', 'ignore')
            except (KeyError, zipfile.BadZipFile) as exc:
                raise UserError(_("That .docx file could not be opened.")) from exc
            xml = re.sub(r'</w:p>', '\n', xml)
            text = re.sub(r'<[^>]+>', '', xml)
        else:
            text = payload.decode('utf-8', 'ignore')

        text = '\n'.join(line.strip() for line in text.splitlines() if line.strip())
        if not text:
            raise UserError(_(
                "No text could be read from %(name)s. A scanned CV is an "
                "image — this module does not run OCR.", name=attachment.name))
        return attachment, text[:MAX_RESUME_CHARS]

    # ------------------------------------------------------------------
    def action_ai_screen_resume(self):
        """Read the CV, score it, and act on the verdict."""
        self.ensure_one()
        Llm = self.env['etp.llm']
        Llm._assert_ready()
        param = self.env['ir.config_parameter'].sudo()

        attachment, resume = self._ai_resume_text()
        job = self.job_id
        job_brief = '\n'.join(filter(None, [
            'Role: %s' % (job.name or self.partner_name or 'Unspecified'),
            'Department: %s' % (job.department_id.name or '—') if job else '',
            self._ai_plain(getattr(job, 'description', False)),
            self._ai_plain(getattr(job, 'responsibilities', False)),
        ]))

        # Two prompts, in order. The global one is the method — how to score
        # and what shape to answer in — and is the same for every role. The
        # job's own notes are the criteria for this position. Global first, so
        # a position cannot quietly redefine the scoring contract the rest of
        # the pipeline depends on.
        system = param.get_param('etp_recruitment_ai.resume_prompt') or ''
        role_notes = (job.ai_resume_prompt or '').strip() if job else ''
        if role_notes:
            system = '%s\n\nFOR THIS ROLE SPECIFICALLY\n%s' % (system, role_notes)

        answer = Llm.chat(
            system,
            "JOB\n%s\n\nCANDIDATE CV\n%s" % (job_brief or 'Not specified.', resume),
            as_json=True)

        score = self._ai_float(answer.get('score'))
        threshold = float(param.get_param('etp_recruitment_ai.resume_pass_score') or 60.0)
        # The score is the decision. A model that returns a verdict
        # disagreeing with its own number would otherwise silently override
        # the threshold the company configured.
        verdict = 'pass' if score >= threshold else 'fail'

        self.write({
            'ai_resume_score': score,
            'ai_resume_verdict': verdict,
            'ai_resume_summary': answer.get('summary') or '',
            'ai_resume_strengths': self._ai_lines(answer.get('strengths')),
            'ai_resume_gaps': self._ai_lines(answer.get('gaps')),
            'ai_resume_screened_on': fields.Datetime.now(),
            'ai_resume_file_name': attachment.name,
        })
        self.message_post(body=_(
            "<b>Resume screened</b> — %(score).0f/100 (%(verdict)s), from %(file)s "
            "using the %(prompts)s.<br/>%(summary)s",
            score=score, verdict=dict(VERDICTS)[verdict], file=attachment.name,
            prompts=_("global prompt and this position's screening notes")
            if role_notes else _("global prompt"),
            summary=answer.get('summary') or ''))
        self._ai_apply_resume_verdict(verdict, score)
        return True

    def _ai_apply_resume_verdict(self, verdict, score):
        """Advance or refuse, if the company asked for that.

        Both are off by default and both reuse the pipeline helpers the
        assessment module already defines, so an AI decision looks exactly
        like the same decision made by hand.
        """
        self.ensure_one()
        param = self.env['ir.config_parameter'].sudo()
        on = lambda key: (param.get_param(key) or '').lower() not in ('', '0', 'false')

        # When a selection process is running this candidate, the screening
        # step is the thing to settle: clearing it opens the telephonic round
        # through that module's own chain. Moving stage_id as well would
        # advance the candidate twice — the same reason the assessment module
        # asks _assessment_assignment_is_external before touching the pipeline.
        if self._ai_settle_screening_stage(verdict, score, on):
            return

        if verdict == 'pass' and on('etp_recruitment_ai.resume_advance'):
            following = self._next_recruitment_stage()
            if following:
                self.stage_id = following
                self.message_post(body=_(
                    "Resume passed at %(score).0f. Moved to <b>%(stage)s</b>.",
                    score=score, stage=following.name))
        elif verdict == 'fail' and on('etp_recruitment_ai.resume_refuse'):
            reason = self.env.ref(
                'etp_recruitment_suite.refuse_reason_resume', raise_if_not_found=False)
            self.refuse_for_reason(reason, body=_(
                "Resume screened at %(score).0f, below the mark.", score=score))

    def _ai_settle_screening_stage(self, verdict, score, on):
        """Close the Application Screening step on the screening result.

        Returns True when it handled the verdict, so the caller leaves the
        core pipeline alone. False means no selection process is running this
        candidate and the plain recruitment stages apply instead.
        """
        self.ensure_one()
        # etp_recruitment_process is optional: this module installs on a stock
        # recruitment setup, where there are no steps to settle.
        if 'stage_progress_ids' not in self._fields:
            return False
        screening = self.stage_progress_ids.filtered(
            lambda p: p.stage_type == 'screening'
            and p.state in ('pending', 'in_progress'))[:1]
        if not screening:
            return False

        if verdict == 'pass':
            if not on('etp_recruitment_ai.resume_advance'):
                return False
            screening.score = score
            # action_clear, not a write: closing the step is what opens the
            # next one and hands out whatever that step contains.
            screening.action_clear()
            self.message_post(body=_(
                "Resume passed at %(score).0f — <b>%(stage)s</b> cleared.",
                score=score, stage=screening.selection_stage_id.name))
        else:
            if not on('etp_recruitment_ai.resume_refuse'):
                return False
            screening.score = score
            # Failing a mandatory step refuses the application itself, which
            # is the process module's own behaviour, reversible by an override.
            screening.action_fail()
            self.message_post(body=_(
                "Resume scored %(score).0f — <b>%(stage)s</b> failed.",
                score=score, stage=screening.selection_stage_id.name))
        return True

    # ------------------------------------------------------------------
    @staticmethod
    def _ai_float(value):
        try:
            return max(0.0, min(100.0, float(value)))
        except (TypeError, ValueError):
            return 0.0

    @staticmethod
    def _ai_lines(value):
        if isinstance(value, (list, tuple)):
            return '\n'.join('• %s' % item for item in value if item)
        return value or ''

    @staticmethod
    def _ai_plain(html):
        if not html:
            return ''
        import re
        return re.sub(r'<[^>]+>', ' ', str(html)).strip()
