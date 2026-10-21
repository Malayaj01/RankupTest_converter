const dropZone = document.getElementById('drop-zone');
const fileInput = document.getElementById('file-input');
const browseLink = document.querySelector('.browse-link');
const statusDiv = document.getElementById('status-message');
const examNameInput = document.getElementById('exam-name');

// Pre-fill today's date
document.addEventListener('DOMContentLoaded', () => {
    const dateInput = document.getElementById('exam-date');
    if (dateInput) {
        dateInput.value = new Date().toISOString().split('T')[0];
    }
});

// Drag and drop handlers
dropZone.addEventListener('dragover', (e) => {
    e.preventDefault();
    dropZone.classList.add('dragover');
    dropZone.style.borderColor = 'var(--primary)';
});

dropZone.addEventListener('dragleave', () => {
    dropZone.classList.remove('dragover');
    dropZone.style.borderColor = 'var(--border-color)';
});

dropZone.addEventListener('drop', (e) => {
    e.preventDefault();
    dropZone.classList.remove('dragover');
    dropZone.style.borderColor = 'var(--border-color)';
    const files = e.dataTransfer.files;
    if (files.length) handleFile(files[0]);
});

// Click handlers
browseLink.addEventListener('click', (e) => {
    e.stopPropagation();
    fileInput.click();
});

dropZone.addEventListener('click', () => {
    fileInput.click();
});

fileInput.addEventListener('change', () => {
    if (fileInput.files.length) handleFile(fileInput.files[0]);
});

// Describe a failed response without assuming it carries JSON.
// The server sends JSON errors, but a proxy timeout, an oversized upload or a
// dropped connection can return HTML or nothing at all - and calling
// response.json() on those throws "Unexpected end of JSON input", hiding the
// real problem.
async function describeError(response) {
    const status = `HTTP ${response.status}${response.statusText ? ' ' + response.statusText : ''}`;

    if (response.status === 413) {
        return 'File too large. The maximum upload size is 5 MB.';
    }

    let body = '';
    try {
        body = (await response.text()).trim();
    } catch (e) {
        return `${status} (response body could not be read)`;
    }

    if (!body) {
        return `${status} - empty response. The server may have timed out or restarted mid-request.`;
    }

    try {
        const parsed = JSON.parse(body);
        if (parsed && parsed.error) return parsed.error;
    } catch (e) {
        // Not JSON, most likely an HTML error page from a proxy.
    }
    return status;
}

async function handleFile(file) {
    // Validate File Type
    if (!file.name.endsWith('.xlsx')) {
        showStatus('Please upload an Excel file (.xlsx)', 'error');
        return;
    }

    // Extract all input values
    const examName = document.getElementById('exam-name').value.trim();
    const testType = document.getElementById('test-type').value.trim();
    const examDate = document.getElementById('exam-date').value;
    const subject = document.getElementById('subject').value.trim();
    const topic = document.getElementById('topic').value.trim();
    const totalQuestions = document.getElementById('total-questions').value.trim();
    const totalMarks = document.getElementById('total-marks').value.trim();

    // Validate all inputs are provided
    if (!examName || !testType || !examDate || !subject || !topic || !totalQuestions || !totalMarks) {
        showStatus('Please fill in all metadata fields first.', 'error');
        return;
    }

    showStatus('Generating PDF... Please wait.', 'loading');

    const formData = new FormData();
    formData.append('file', file);
    formData.append('exam_name', examName);
    formData.append('test_type', testType);
    formData.append('exam_date', examDate);
    formData.append('subject', subject);
    formData.append('topic', topic);
    formData.append('total_questions', totalQuestions);
    formData.append('total_marks', totalMarks);

    try {
        // Use relative path so it works on localhost AND ngrok
        const response = await fetch('/convert', {
            method: 'POST',
            body: formData
        });

        if (!response.ok) {
            throw new Error(await describeError(response));
        }

        const blob = await response.blob();
        const url = window.URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = `RankUp_${examName.replace(/\s+/g, '_')}.pdf`;
        document.body.appendChild(a);
        a.click();
        
        // Use a timeout to give the browser time to initiate the download 
        // before we revoke the URL. Otherwise, it generates a 0-byte file!
        setTimeout(() => {
            window.URL.revokeObjectURL(url);
            a.remove();
        }, 1000);

        showStatus('Success! Download started.', 'success');

        // Reset after success
        fileInput.value = '';
        setTimeout(() => {
            statusDiv.style.display = 'none';
        }, 5000);

    } catch (error) {
        showStatus('Error: ' + error.message, 'error');
    }
}

function showStatus(msg, type) {
    statusDiv.textContent = msg;
    statusDiv.className = 'status ' + type; // success, error, or loading
    statusDiv.style.display = 'block';
}
