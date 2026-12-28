"""Generate only from the fictional candidate's curated facts. No file inputs."""
from io import BytesIO
from xml.sax.saxutils import escape

from docx import Document
from docx.shared import Pt, Inches
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import SimpleDocTemplate, Paragraph

from .scenario import CANDIDATE, COMPANIES, DOMAINS, TRACKS, CURRENT_JOB, EARLIER_JOB, EARLIER_WORK

FORMATS = {"pdf": "application/pdf", "txt": "text/plain",
           "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}
APPROACH = (
    "I would start by replaying a late delivery against a closed day and reconciling the totals before releasing a backfill.",
    "I would first agree on a compatibility contract with one partner and test it against two versions of a payload.",
    "I would trace one disputed event from source to dashboard and agree on its grain with both reporting teams.",
    "I would first split cycle time by segment and check whether a shift in the customer mix explains the change.",
    "I would define eligibility before exposure and review sample balance before interpreting any change in activation.",
    "I would simulate a worker restart between processing and acknowledgement, then check for duplicate effects.",
)


def compose(detail):
    if not detail["eligible"]:
        raise ValueError("More evidence or a higher score is required")
    i = next(i for i, row in enumerate(TRACKS) if row[0] == detail["title"])
    company = detail["company"]
    domain = DOMAINS[COMPANIES.index(company)]
    title, skills, task, milestone, evidence = TRACKS[i]
    other = TRACKS[(2, 5, 3, 4, 2, 1)[i]][4]
    return {
        "resume": [CANDIDATE, title, f"Application to {company}",
                   "Profile", f"Python and SQL practitioner focused on {domain}. "
                   f"Interested in helping the team {task}.",
                   "Core skills", skills,
                   "Selected experience", CURRENT_JOB,
                   evidence, other, "Earlier work", EARLIER_JOB, EARLIER_WORK,
                   "First project", f"Proposed deliverable for {company}: {milestone}."],
        "letter": [CANDIDATE, f"Application for {title}", f"Dear {company} team,",
                   f"Your work in {domain} caught my attention because you need someone to {task}. "
                   f"I would welcome the chance to deliver {milestone}.",
                   f"My experience at Lakeglass Studio includes the following work. {evidence} {other}",
                   APPROACH[i], "I would be glad to walk through a relevant example and discuss how your team measures success.",
                   "Kind regards,", CANDIDATE],
    }


HEADINGS = {"Profile", "Core skills", "Selected experience", "Earlier work", "First project"}
FOOTER = "Fictional candidate / Offline portfolio demonstration"


def render(lines, fmt):
    if fmt == "txt":
        return ("\n\n".join([*lines, FOOTER])+"\n").encode()
    buf = BytesIO()
    if fmt == "docx":
        doc = Document()
        meta = doc.core_properties
        meta.author, meta.last_modified_by, meta.comments = "Portfolio demo", "", ""
        doc.sections[0].left_margin = doc.sections[0].right_margin = Inches(1)
        for index, line in enumerate([*lines, FOOTER]):
            heading = line in HEADINGS
            para = doc.add_paragraph(style="Title" if not index else "Heading 2" if heading else "Normal")
            para.paragraph_format.space_after = Pt(6)
            para.paragraph_format.space_before = Pt(9 if heading else 0)
            run = para.add_run(line)
            run.font.name = "Times New Roman"
            run.font.size = Pt(19 if not index else 10 if line == FOOTER else 12)
            run.bold = index <= 1 or heading
        doc.save(buf)
    elif fmt == "pdf":
        doc = SimpleDocTemplate(buf, author="Portfolio demo", title=lines[1], invariant=1)
        flow = []
        for index, line in enumerate([*lines, FOOTER]):
            heading = line in HEADINGS
            size = 21 if not index else 10 if line == FOOTER else 12
            style = ParagraphStyle("body", fontName="Helvetica-Bold" if index <= 1 or heading else "Helvetica",
                                   fontSize=size, leading=size*1.35, spaceAfter=8,
                                   spaceBefore=9 if heading or line == FOOTER else 0,
                                   textColor="#1855ac" if heading else "#172d49")
            flow.append(Paragraph(escape(line), style))
        doc.build(flow)
    else:
        raise ValueError("Unknown format")
    return buf.getvalue()
