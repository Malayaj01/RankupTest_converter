import os
import re
import time
import pandas as pd
from flask import Flask, request, send_file, jsonify, render_template_string
from flask_cors import CORS
import subprocess
import tempfile
import shutil
import io
import traceback

app = Flask(__name__, static_folder='../frontend', static_url_path='')
CORS(app)

# Limit upload size to 5 MB
app.config['MAX_CONTENT_LENGTH'] = 5 * 1024 * 1024

@app.route('/')
def index():
    return send_file('../frontend/index.html')

def find_chrome_binary():
    """Find Chrome or Chromium binary — works on both Windows and Linux."""
    
    # Linux paths (Docker / cloud servers)
    linux_paths = [
        '/usr/bin/chromium',
        '/usr/bin/chromium-browser',
        '/usr/bin/google-chrome',
        '/usr/bin/google-chrome-stable',
    ]
    
    # Windows paths (local development)
    windows_paths = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    
    # Check PATH first
    for name in ['chromium', 'chromium-browser', 'google-chrome', 'google-chrome-stable']:
        if shutil.which(name):
            return shutil.which(name)
    
    # Windows: also check Edge (compatible flags)
    if os.name == 'nt':
        for name in ['chrome', 'msedge']:
            if shutil.which(name):
                return shutil.which(name)
    
    # Check known paths
    paths = linux_paths if os.name != 'nt' else windows_paths
    for path in paths:
        if os.path.exists(path):
            return path
    
    return None

# Glyphs that unambiguously mark the start of a bullet point
BULLET_GLYPHS = u'•●▪‣∙◦·➤➢▶✓✔☑'

# A leading list marker on one point: "1." "2)" "(3)" "(i)" / "•" "-" "*"
_LEADING_GLYPH_RE = re.compile(u'^[\s\-–—*' + re.escape(BULLET_GLYPHS) + u']+')
_LEADING_NUM_RE = re.compile(u'^\(\s*(?:\d{1,2}|[ivxIVX]{1,5})\s*[.)\]]\s*'
                             u'|^(?:\d{1,2}|[ivxIVX]{1,5})\s*[.)]\s+')

# Separators already present inside a single-line cell
_INLINE_GLYPH_RE = re.compile(u'[' + re.escape(BULLET_GLYPHS) + u']+')
_INLINE_NUM_RE = re.compile(u'(?<![^\s।.;:])\(?\s*\d{1,2}\s*[.)]\s+')

# Sentence end: Hindi danda, or Latin . ? !
_SENTENCE_RE = re.compile(u'(?<=[।?!])\s+|(?<=\.)\s+')


def _clean_point(text):
    """Strip any leading list marker (glyph, dash or numbering) off one point."""
    p = text.strip()
    p = _LEADING_GLYPH_RE.sub('', p, count=1)
    p = _LEADING_NUM_RE.sub('', p, count=1)
    return p.strip()


# Characters that legitimately end a point
SENTENCE_ENDS = u'।.?!'


def _merge_fragments(points):
    """Fold stray fragments back into the previous point.

    A fragment is stray if it carries no letters/digits at all, or is a bare
    stub with no sentence end. Short Devanagari words are kept as-is.
    """
    merged = []
    for p in points:
        stray = ((not any(ch.isalnum() for ch in p))
                 or (len(p) < 3 and p[-1] not in SENTENCE_ENDS))
        if merged and stray:
            merged[-1] = (merged[-1] + ' ' + p).strip()
        else:
            merged.append(p)
    return merged


def split_explanation(text):
    """
    Break one explanation cell into individual points for bullet rendering.

    Precedence, so however the cell was typed is respected:
      1. explicit line breaks (Alt+Enter in Excel)
      2. bullet glyphs or numbering already typed into the text
      3. sentence boundaries (Hindi danda, or . ? !)

    A single-sentence explanation simply comes back as one point.
    """
    if text is None:
        return []
    if not isinstance(text, str):
        if pd.isna(text):
            return []
        text = str(text)

    raw = str(text).strip()
    if not raw:
        return []

    # 1. Line breaks (Alt+Enter) - the author's own separation wins.
    # splitlines() covers CRLF / CR / LF without needing escapes.
    lines = [l for l in (_clean_point(l) for l in raw.splitlines()) if l]
    if not lines:
        return []
    if len(lines) > 1:
        return _merge_fragments(lines)
    s = lines[0]

    # 2. Markers already in the text
    for pattern in (_INLINE_GLYPH_RE, _INLINE_NUM_RE):
        parts = [p for p in (_clean_point(p) for p in pattern.split(s)) if p]
        if len(parts) > 1:
            return _merge_fragments(parts)

    # 3. Fall back to sentences
    sentences = [p for p in (_clean_point(p) for p in _SENTENCE_RE.split(s)) if p]
    if len(sentences) > 1:
        return _merge_fragments(sentences)

    return [s]


# Lead-out phrases that close a statement-list question ("...of the above, which
# is correct?"). Extend this tuple if a paper uses a wording that is not here.
QUESTION_TAIL_HINTS = (
    u'उपर्युक्त', u'उपरोक्त', u'उपर्यक्त',
    u'सही कूट', u'सही युग्म', u'सही उत्तर', u'गलत कथन', u'कूट है',
    u'इनमें से कौन', u'इनमे से कौन', u'निम्न में से कौन',
    u'Which of the above', u'How many of the above',
    u'Select the correct', u'Choose the correct',
)

# A statement marker inside question text: "1)", "(1)" or "1.".
# The lookbehind keeps it from firing on things glued to a word, a longer number
# or a range - so "1985", "2006-07", "(1-5)" and "10.41" are all left alone.
_QNUM_RE = re.compile(u'(?<![0-9A-Za-z\u0900-\u097F,./-])'
                      u'\(?(?P<n>\d{1,2})(?P<close>[).])(?!\d)')


def _split_tail(text):
    """Peel a trailing lead-out phrase off the last statement."""
    cut = None
    for hint in QUESTION_TAIL_HINTS:
        pos = text.find(hint)
        while pos > 0:
            if text[pos - 1].isspace() and (cut is None or pos < cut):
                cut = pos
                break
            pos = text.find(hint, pos + 1)
    if cut is None:
        return text, ''
    return text[:cut].strip(), text[cut:].strip()


def split_question(text):
    """
    Structure a question into stem + numbered statement lines + trailing lead-out.

    Returns {'stem': str, 'points': [{'label', 'text'}], 'tail': str}.

    'points' is empty unless the question really carries an embedded numbered
    list, in which case 'stem' holds the whole question and it renders exactly
    as it always did. The list is only accepted when the markers run 1, 2, 3...
    in order, which keeps stray digits from being mistaken for a marker.

    The author's own numbers are preserved, never regenerated - the options
    refer back to them.
    """
    if text is None:
        return {'stem': '', 'points': [], 'tail': ''}
    if not isinstance(text, str):
        if pd.isna(text):
            return {'stem': '', 'points': [], 'tail': ''}
        text = str(text)

    # Collapse Alt+Enter breaks and runs of spaces; the markers drive the layout
    flat = ' '.join(l.strip() for l in text.splitlines() if l.strip())
    flat = re.sub(u'\s+', ' ', flat).strip()
    if not flat:
        return {'stem': '', 'points': [], 'tail': ''}

    marks = list(_QNUM_RE.finditer(flat))
    sequential = (len(marks) >= 2
                  and all(int(m.group('n')) == i + 1 for i, m in enumerate(marks)))
    if not sequential:
        return {'stem': flat, 'points': [], 'tail': ''}

    stem = flat[:marks[0].start()].strip()
    points = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(flat)
        body = flat[m.end():end].strip()
        points.append({'label': m.group('n') + m.group('close'), 'text': body})

    tail = ''
    if points:
        points[-1]['text'], tail = _split_tail(points[-1]['text'])
        if not points[-1]['text']:
            points.pop()

    return {'stem': stem, 'points': points, 'tail': tail}


def generate_html_pdf(df, output_path, exam_name='Exam Name', test_type='Daily Test', subject='', topic='', exam_date='', total_questions='', total_marks=''):
    # HTML Template
    template = """
    <!DOCTYPE html>
    <html lang="hi">
    <head>
        <meta charset="UTF-8">
        <style>
            @font-face {
                font-family: 'Tiro Hindi';
                src: url('{{ font_path_regular }}') format('truetype');
                font-weight: normal;
                font-style: normal;
            }
            @font-face {
                font-family: 'Tiro Hindi';
                src: url('{{ font_path_italic }}') format('truetype');
                font-weight: normal;
                font-style: italic;
            }
            
            @page {
                margin: 40px;
                size: A4;
            }

            body { 
                font-family: 'Tiro Hindi', 'Mangal', 'Nirmala UI', sans-serif;
                margin: 0;
                padding: 0;
                font-size: 14px;
            }
            
            /* Cover Page Styles */
            .first-page {
                page-break-after: always;
                break-after: page;
                box-sizing: border-box;
                height: 980px;
                position: relative;
            }
            
            .cover-header {
                display: flex;
                flex-direction: column;
                align-items: center;
                margin-top: 10px;
                margin-bottom: 20px;
            }
            .header-logo {
                width: 130px;
                height: 130px;
                object-fit: contain;
                margin-bottom: 15px;
                background-color: #FFFFFF;
                border-radius: 50%;
                padding: 12px;
                border: 2px solid #004D20;
                box-shadow: 0 4px 10px rgba(0, 0, 0, 0.08);
            }
            .main-title {
                text-align: center;
                font-size: 34px;
                font-weight: 800;
                color: #004D20;
                margin: 0;
                text-transform: uppercase;
                letter-spacing: 1px;
                border-bottom: 3px double #004D20;
                padding-bottom: 5px;
            }
            
            .exam-banner {
                text-align: center;
                font-size: 24px;
                font-weight: bold;
                background-color: #FFFDF5;
                border-top: 3px solid #004D20;
                border-bottom: 3px solid #004D20;
                position: relative;
                padding: 12px 20px;
                margin: 20px auto;
                width: 90%;
                color: #000;
            }
            .exam-banner::before {
                content: '';
                position: absolute;
                left: 0;
                top: -5px;
                bottom: -5px;
                width: 8px;
                background-color: #004D20;
            }
            .exam-banner::after {
                content: '';
                position: absolute;
                right: 0;
                top: -5px;
                bottom: -5px;
                width: 8px;
                background-color: #004D20;
            }
            
            .test-type-container {
                text-align: center;
                margin: 15px 0;
            }
            .test-type-box {
                display: inline-block;
                border: 2px dashed #C2410C;
                background-color: #FFF7ED;
                border-radius: 12px;
                padding: 8px 24px;
                font-size: 18px;
                font-weight: bold;
                color: #C2410C;
            }
            
            .meta-table {
                width: 90%;
                margin: 20px auto;
                border: 2px solid #000 !important;
                border-collapse: collapse;
            }
            .meta-table td {
                padding: 15px !important;
                font-size: 16px !important;
                font-weight: bold !important;
                text-align: left !important;
                border: none !important;
            }
            
            .slogan {
                text-align: center;
                font-size: 18px;
                font-style: italic;
                margin: 15px 0;
                font-weight: bold;
                color: #374151;
            }
            
            .decorative-divider {
                width: 90%;
                margin: 20px auto;
                position: relative;
                display: flex;
                align-items: center;
                justify-content: center;
            }
            .divider-line {
                width: 100%;
                border: none;
                border-top: 2px solid #000;
                margin: 0;
            }
            .line-dot {
                position: absolute;
                width: 8px;
                height: 8px;
                background-color: #000;
                border-radius: 50%;
            }
            .left-dot { left: 0; }
            .right-dot { right: 0; }
            
            .platform-info {
                text-align: center;
                font-size: 15px;
                font-weight: bold;
                color: #000;
                margin: 15px 0 20px;
                line-height: 1.5;
            }
            
            .features-card {
                width: 90%;
                margin: 20px auto;
                background: linear-gradient(135deg, #F8FAFC 0%, #F1F5F9 100%);
                border: 1px solid #CBD5E1;
                border-left: 5px solid #004D20;
                border-radius: 12px;
                padding: 20px 24px;
                text-align: left;
                box-sizing: border-box;
                box-shadow: 0 4px 6px -1px rgba(0, 0, 0, 0.05);
            }
            .features-title {
                font-size: 18px;
                font-weight: bold;
                margin-bottom: 12px;
                color: #004D20;
                border-bottom: 2px solid #E2E8F0;
                padding-bottom: 8px;
            }
            .features-list {
                margin: 0;
                padding: 0;
                list-style: none;
            }
            .features-list li {
                display: flex;
                align-items: flex-start;
                margin-bottom: 10px;
                gap: 10px;
            }
            .features-list li:last-child {
                margin-bottom: 0;
            }
            .feature-icon {
                color: #059669;
                font-weight: bold;
                font-size: 16px;
                line-height: 1.4;
            }
            .feature-text {
                font-size: 14px;
                color: #334155;
                line-height: 1.6;
            }
            
            .cover-footer {
                text-align: center;
                width: 100%;
                margin: 45px auto 10px;
                box-sizing: border-box;
            }
            .download-pill {
                display: inline-block;
                background-color: #F59E0B;
                color: #000;
                font-weight: 800;
                font-size: 14px;
                padding: 10px 22px;
                border-radius: 30px;
                border: 2px solid #B45309;
                text-transform: uppercase;
            }

            /* Table for Layout Control */
            .questions-table {
                width: 100%;
                border-collapse: collapse;
            }
            
            /* Header */
            thead th {
                border: none;
                text-align: right;
                font-weight: bold;
                font-size: 16px;
                padding-bottom: 10px;
                border-bottom: 2px solid #000;
            }
            
            /* Footer */
            tfoot td {
                border: none;
                text-align: center;
            }
            .footer-pill-container {
                text-align: center;
                padding-top: 10px;
                border-top: 1px solid #ccc;
            }
            .footer-download-pill {
                display: inline-block;
                background-color: #F59E0B;
                color: #000;
                font-weight: 800;
                font-size: 11px;
                padding: 6px 20px;
                border-radius: 20px;
                border: 2px solid #B45309;
                text-transform: uppercase;
                letter-spacing: 0.5px;
            }
            
            /* Questions Layout */
            .two-column-layout {
                column-count: 2;
                column-gap: 40px;
                column-rule: 1px solid #ccc;
                text-align: left;
                margin-top: 0;
            }
            
            .question-block {
                break-inside: avoid;
                margin-bottom: 15px;
                padding-right: 10px;
            }
            
            .q-text { font-weight: bold; margin-bottom: 5px; }

            /* Numbered statements embedded in the question */
            .q-statements {
                font-weight: bold;
                margin: 0 0 5px 14px;
            }
            .q-statement {
                display: flex;
                align-items: flex-start;
                gap: 6px;
                margin-bottom: 2px;
                break-inside: avoid;
            }
            .q-stmt-num { flex-shrink: 0; }
            .q-tail { font-weight: bold; margin-bottom: 5px; }
            
            .options {
                margin-left: 20px;
            }
            .option { margin-bottom: 2px; }
            
            .answer-key-section {
                break-before: page;
                column-count: 1;
                margin-top: 20px;
            }
            
            .ans-item { margin-bottom: 12px; break-inside: avoid; }

            /* Explanation Points */
            .explanation { margin: 5px 0 0 12px; }
            .exp-label {
                font-weight: bold;
                font-size: 13px;
                color: #004D20;
                margin-bottom: 4px;
            }
            .exp-list {
                margin: 0;
                padding: 0;
                list-style: none;
            }
            .exp-list li {
                display: flex;
                align-items: flex-start;
                gap: 8px;
                margin-bottom: 4px;
                break-inside: avoid;
            }
            .exp-list li:last-child { margin-bottom: 0; }
            .exp-icon {
                color: #059669;
                font-weight: bold;
                font-size: 13px;
                line-height: 1.55;
                flex-shrink: 0;
            }
            .exp-text {
                font-style: italic;
                color: #333;
                font-size: 13px;
                line-height: 1.55;
            }
            
            h1 { text-align: center; margin-bottom: 5px; }
            .meta { text-align: center; margin-bottom: 20px; font-size: 12px; color: #555; }
            
            /* Watermark */
            .watermark {
                position: fixed;
                top: 50%;
                left: 50%;
                transform: translate(-50%, -50%) rotate(0deg);
                opacity: 0.06;
                z-index: -1;
                width: 60%;
                max-width: 500px;
            }
        </style>
    </head>
    <body>
        <!-- Watermark (repeats on all pages because of position: fixed) -->
        <img class="watermark" src="{{ watermark_url }}" alt="Watermark">
        
        <!-- First Page / Cover Page -->
        <div class="first-page">
            <div class="cover-header">
                <img class="header-logo" src="{{ logo_url }}" alt="RankUP Logo">
                <div class="main-title">RankUP टेस्ट सीरीज</div>
            </div>
            
            <div class="exam-banner">
                {{ exam_name }}
            </div>
            
            <div class="test-type-container">
                <div class="test-type-box">
                    Test Type - {{ test_type }}
                </div>
            </div>
            
            <table class="meta-table">
                <tr>
                    <td style="width: 50%; border-right: 2px solid #000 !important;">
                        <strong>Subject -</strong> {{ subject }}
                    </td>
                    <td style="width: 50%;">
                        <strong>Topic -</strong> {{ topic }}
                    </td>
                </tr>
            </table>
            
            <div class="slogan">"Daily Topic, Daily Test"</div>
            
            <div class="decorative-divider">
                <span class="line-dot left-dot"></span>
                <hr class="divider-line">
                <span class="line-dot right-dot"></span>
            </div>
            
            <div class="platform-info">
                A unique test series platform for Specially RAS and other RPSC exams
            </div>
            
            <div class="features-card">
                <div class="features-title">टेस्ट सीरीज की विशेषताएं -</div>
                <ul class="features-list">
                    <li>
                        <span class="feature-icon">✓</span>
                        <div class="feature-text">टेस्ट में शामिल सभी प्रश्न <strong>RPSC के नवीनतम पैटर्न</strong> पर आधारित है।</div>
                    </li>
                    <li>
                        <span class="feature-icon">✓</span>
                        <div class="feature-text">सभी प्रश्न <strong>मूल प्रामाणिक पुस्तकों</strong> की सहायता से तैयार किए जाते हैं।</div>
                    </li>
                    <li>
                        <span class="feature-icon">✓</span>
                        <div class="feature-text">टेस्ट तैयार करने में <strong>RBSE, NCERT, NIOS</strong> की पुस्तकों के साथ - साथ <strong>हिंदी ग्रन्थ अकादमी</strong> की पुस्तकों की मदद ली जाती है।</div>
                    </li>
                    <li>
                        <span class="feature-icon">✓</span>
                        <div class="feature-text"><strong>Current Affairs</strong> के लिए टेस्ट सीरीज में विशेष रूप से <strong>Newspaper, सुजस बुलेटिन, PIB सारांश और DIPR वेबसाइट</strong> से प्रश्न तैयार किए जाते हैं।</div>
                    </li>
                </ul>
            </div>
            
            <div class="cover-footer">
                <span class="download-pill">
                    Download App on Play Store - RankUP
                </span>
            </div>
        </div>

        <!-- Main Content Table (Page 2 onwards) -->
        <table class="questions-table">
            <thead>
                <tr>
                    <th>
                        {{ exam_name }}
                    </th>
                </tr>
                <!-- Spacer Row: Repeats on every page to give breathing room -->
                <tr style="height: 30px;">
                    <th style="border: none;"></th>
                </tr>
            </thead>
            <tfoot>
                <tr>
                    <td>
                        <div class="footer-pill-container">
                            <span class="footer-download-pill">
                                DOWNLOAD APP ON PLAY STORE - RANKUP
                            </span>
                        </div>
                    </td>
                </tr>
            </tfoot>
            <tbody>
                <tr>
                    <td>
                        <!-- Main Content -->
                        <div class="two-column-layout">
                            {% for row in questions %}
                            <div class="question-block">
                                <div class="q-text">{{ loop.index }}. {{ row.question_parts.stem }}</div>
                                {% if row.question_parts.points %}
                                <div class="q-statements">
                                    {% for pt in row.question_parts.points %}
                                    <div class="q-statement">
                                        <span class="q-stmt-num">{{ pt.label }}</span>
                                        <span class="q-stmt-text">{{ pt.text }}</span>
                                    </div>
                                    {% endfor %}
                                </div>
                                {% endif %}
                                {% if row.question_parts.tail %}
                                <div class="q-tail">{{ row.question_parts.tail }}</div>
                                {% endif %}
                                <div class="options">
                                    <div class="option">A) {{ row.optionA }}</div>
                                    <div class="option">B) {{ row.optionB }}</div>
                                    <div class="option">C) {{ row.optionC }}</div>
                                    <div class="option">D) {{ row.optionD }}</div>
                                </div>
                            </div>
                            {% endfor %}
                        </div>

                        <div class="answer-key-section">
                            <h2>Answer Key & Explanations</h2>
                            <div style="border-bottom: 1px solid #000; margin-bottom: 20px;"></div>
                            {% for row in questions %}
                            <div class="ans-item">
                                <b>Q{{ loop.index }}:</b> {{ row.correctAnswer }}
                                {% if row.explanation_points %}
                                <div class="explanation">
                                    <div class="exp-label">Exp:</div>
                                    <ul class="exp-list">
                                        {% for point in row.explanation_points %}
                                        <li>
                                            <span class="exp-icon">✓</span>
                                            <span class="exp-text">{{ point }}</span>
                                        </li>
                                        {% endfor %}
                                    </ul>
                                </div>
                                {% endif %}
                            </div>
                            {% endfor %}
                        </div>
                    </td>
                </tr>
            </tbody>
        </table>
    </body>
    </html>
    """
    
    # Absolute font paths for rendering
    base_dir = os.path.abspath(os.path.dirname(__file__))
    font_reg = os.path.join(base_dir, 'fonts', 'TiroDevanagariHindi-Regular.ttf').replace('\\', '/')
    font_it = os.path.join(base_dir, 'fonts', 'TiroDevanagariHindi-Italic.ttf').replace('\\', '/')
    
    # Prepare data
    records = df.to_dict('records')
    # Filter out NaN
    for r in records:
        for k, v in r.items():
            if pd.isna(v):
                r[k] = ""
        # Split the explanation into bullet points (added after the NaN pass
        # so it is not mutating the dict mid-iteration)
        r['explanation_points'] = split_explanation(r.get('explanation', ''))
        r['question_parts'] = split_question(r.get('question', ''))
    
    # Watermark logic
    watermark_path = os.path.join(base_dir, 'watermark.png')
    watermark_url = ''
    if os.path.exists(watermark_path):
        watermark_url = 'file:///' + watermark_path.replace('\\', '/')
    
    html_content = render_template_string(
        template, 
        questions=records, 
        exam_name=exam_name,
        test_type=test_type,
        subject=subject,
        topic=topic,
        exam_date=exam_date,
        total_questions=total_questions,
        total_marks=total_marks,
        font_path_regular='file:///' + font_reg,
        font_path_italic='file:///' + font_it,
        watermark_url=watermark_url,
        logo_url=watermark_url
    )
    
    # Write to temp file
    fd, html_file = tempfile.mkstemp(suffix=".html")
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        f.write(html_content)
        
    chrome_bin = find_chrome_binary()
    if not chrome_bin:
        raise Exception("Chrome/Chromium not found. Please install Chrome or Chromium to generate PDFs.")
        
    # Convert path to a proper file URI
    html_file_url = f"file:///{html_file.replace(os.sep, '/')}"
    
    # Create a temporary user data dir to isolate this browser instance
    user_data_dir = tempfile.mkdtemp(prefix="chrome_temp_")
    
    # Chrome/Chromium command (flags are compatible with Edge)
    cmd = [
        chrome_bin,
        '--headless=new',
        '--disable-gpu',
        '--no-sandbox',
        '--no-first-run',
        '--no-pdf-header-footer',
        '--allow-file-access-from-files',
        '--disable-extensions',
        '--disable-background-networking',
        '--disable-sync',
        '--disable-default-apps',
        '--disable-component-update',
        '--disable-dev-shm-usage',       # Important for Docker (shared memory)
        '--disable-software-rasterizer',
        f'--user-data-dir={user_data_dir}',
        f'--print-to-pdf={output_path}',
        html_file_url
    ]
    
    try:
        creation_flags = 0x08000000 if os.name == 'nt' else 0
        result = subprocess.run(
            cmd, capture_output=True, text=True,
            creationflags=creation_flags, timeout=60
        )
        
        # Browser may delegate the print job asynchronously — poll for the PDF
        max_wait = 15  # seconds
        poll_interval = 0.5
        waited = 0
        while waited < max_wait:
            if os.path.exists(output_path) and os.path.getsize(output_path) > 0:
                break
            time.sleep(poll_interval)
            waited += poll_interval
        
        pdf_size = os.path.getsize(output_path) if os.path.exists(output_path) else 0
        
        if pdf_size == 0:
            err_msg = result.stderr or result.stdout or "No output from Chrome/Chromium"
            raise Exception(f"PDF generation failed. Browser output: {err_msg}")
    finally:
        if os.path.exists(html_file):
            os.remove(html_file)
        try:
            shutil.rmtree(user_data_dir, ignore_errors=True)
        except Exception:
            pass

@app.route('/convert', methods=['POST'])
def convert_to_pdf():
    if 'file' not in request.files:
        return jsonify({'error': 'No file part'}), 400
    
    file = request.files['file']
    if file.filename == '':
        return jsonify({'error': 'No selected file'}), 400
    
    if file:
        try:
            # Read Excel
            df = pd.read_excel(file)
            
            # Basic validation
            required_cols = ['question', 'optionA', 'optionB', 'optionC', 'optionD', 'correctAnswer']
            if not all(col in df.columns for col in required_cols):
                return jsonify({'error': f'Missing columns. Required: {required_cols}'}), 400
            
            # Generate PDF via Chrome/Chromium
            with tempfile.NamedTemporaryFile(suffix='.pdf', delete=False) as tmp_pdf:
                pdf_path = tmp_pdf.name
                
            exam_name = request.form.get('exam_name', 'Exam Name')
            test_type = request.form.get('test_type', 'Daily Test')
            exam_date = request.form.get('exam_date', '')
            subject = request.form.get('subject', '')
            topic = request.form.get('topic', '')
            total_questions = request.form.get('total_questions', '')
            total_marks = request.form.get('total_marks', '')
            
            generate_html_pdf(
                df=df,
                output_path=pdf_path,
                exam_name=exam_name,
                test_type=test_type,
                subject=subject,
                topic=topic,
                exam_date=exam_date,
                total_questions=total_questions,
                total_marks=total_marks
            )
            
            # Read PDF to memory and clean up temp file
            with open(pdf_path, 'rb') as f:
                data = io.BytesIO(f.read())
            
            os.remove(pdf_path)
            
            return send_file(
                data,
                as_attachment=True,
                download_name='question_paper.pdf',
                mimetype='application/pdf'
            )
            
        except Exception as e:
            traceback.print_exc()
            return jsonify({'error': str(e)}), 500

if __name__ == '__main__':
    app.run(debug=False, port=5001)
