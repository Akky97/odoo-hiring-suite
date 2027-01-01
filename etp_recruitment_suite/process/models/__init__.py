# The selection process itself
from . import hr_job_selection_stage
from . import hr_job
from . import hr_job_jd
from . import hr_applicant_stage_progress
from . import hr_applicant
from . import telephonic_round_wizard

# Bridges: the engines know nothing about stages, so the wiring lives here
from . import bridge_assessment_stage
from . import bridge_assessment_progress
from . import bridge_assessment_telephonic
from . import bridge_interview_stage
from . import bridge_interview_progress
