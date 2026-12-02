frappe.pages['copilot-chat'].on_page_load = function(wrapper) {
    var page = frappe.ui.make_app_page({
        parent: wrapper,
        title: 'KG Copilot',
        single_column: true
    });

    $(wrapper).html(frappe.render_template("copilot_chat", {}));

    init_chat(wrapper);
};

function init_chat(wrapper) {
    const $ = wrapper.querySelector.bind(wrapper);
    const messages = $('#messages');
    const input = $('#query');
    const send = $('#send');

    function escapeHtml(t) {
        return t.replace(/&/g, '&').replace(/</g, '<').replace(/>/g, '>');
    }

    function addMessage(role, content) {
        const div = document.createElement('div');
        div.style.maxWidth = '85%';
        div.style.alignSelf = role === 'user' ? 'flex-end' : 'flex-start';
        const bubble = document.createElement('div');
        bubble.style.padding = '12px 16px';
        bubble.style.borderRadius = '16px';
        bubble.style.fontSize = '14px';
        bubble.style.lineHeight = '1.5';
        bubble.style.whiteSpace = 'pre-wrap';
        if (role === 'user') {
            bubble.style.background = 'var(--primary-color)';
            bubble.style.color = 'white';
            bubble.style.borderBottomRightRadius = '4px';
        } else {
            bubble.style.background = 'var(--bg-secondary)';
            bubble.style.border = '1px solid var(--border-color)';
            bubble.style.borderBottomLeftRadius = '4px';
        }
        // For bot messages, content is already HTML-safe (we generate it)
        // For user messages, escape to prevent XSS
        const safeContent = role === 'user' ? escapeHtml(content) : content;
        bubble.innerHTML = `<strong>${role === 'user' ? 'You' : 'Copilot'}:</strong><br>${safeContent}`;
        div.appendChild(bubble);
        messages.appendChild(div);
        messages.scrollTop = messages.scrollHeight;
    }

    function addThinking() {
        const div = document.createElement('div');
        div.style.maxWidth = '85%';
        div.style.alignSelf = 'flex-start';
        const bubble = document.createElement('div');
        bubble.style.padding = '12px 16px';
        bubble.style.borderRadius = '16px';
        bubble.style.background = 'var(--bg-secondary)';
        bubble.style.border = '1px solid var(--border-color)';
        bubble.style.borderBottomLeftRadius = '4px';
        bubble.innerHTML = '<em>Thinking\u2026</em>';
        div.appendChild(bubble);
        messages.appendChild(div);
        messages.scrollTop = messages.scrollHeight;
        return div;
    }

    function formatTable(rows, cols) {
        if (!rows.length) return 'No data';
        const headers = cols || Object.keys(rows[0]);
        let html = '<table style="border-collapse: collapse; font-size: 12px; min-width: 400px;">';
        html += '<thead><tr>' + headers.map(h => `<th style="border: 1px solid #444; padding: 6px 10px; text-align: left; background: var(--bg-tertiary);">${h}</th>`).join('') + '</tr></thead>';
        html += '<tbody>' + rows.map(r => '<tr>' + headers.map(h => `<td style="border: 1px solid #444; padding: 6px 10px;">${r[h] ?? ''}</td>`).join('') + '</tr>').join('') + '</tbody>';
        html += '</table>';
        return html;
    }

    // Check if response is a job status / formatted text response
    // These contain markdown bold (**), emojis, and newlines
    function isJobStatusResponse(data) {
        if (!data || !data.answer || typeof data.answer !== 'string') {
            return false;
        }
        const ans = data.answer;
        // Job status responses always have ** markdown bold markers
        // and usually contain emojis and newlines
        return ans.includes('**') || 
               ans.includes('\u2705') ||  // ✅
               ans.includes('\u23F3') ||  // ⏳
               ans.includes('\u2728') ||  // ✨
               ans.includes('\uD83D\uDCCB') ||  // 📋
               ans.includes('\uD83D\uDD29') ||  // 🔩
               ans.includes('\uD83D\uDCC8') ||  // 📈
               ans.includes('\uD83D\uDCB0') ||  // 💰
               ans.includes('\uD83D\uDCCA');    // 📊
    }

    function formatAnswer(answer) {
        if (!answer) return 'No answer';
        
        // If it's already a string answer, use it
        if (typeof answer === 'string') {
            return answer;
        }
        
        // If it has an answer field (formatted text response), use it directly
        if (answer.answer && typeof answer.answer === 'string' && answer.answer.includes('\n')) {
            // Check if it's a job status response (contains emojis and structured lines)
            if (answer.answer.includes('**') || answer.answer.includes('\u2705') || answer.answer.includes('\u23F3') || answer.answer.includes('\u2728') || answer.answer.includes('\uD83D\uDCCB') || answer.answer.includes('\uD83D\uDD29')) {
                return answer.answer.replace(/\n/g, '<br>');
            }
            return answer.answer;
        }
        
        // If it has a summary, show it first
        if (answer.summary) {
            let txt = answer.summary;
            if (answer.data && answer.data.length > 0) {
                txt += '\n\nDetails:\n' + formatTable(answer.data, answer.columns);
            }
            return txt;
        }
        
        // If it has data array, format as table + summary
        if (answer.data && answer.data.length > 0) {
            let summary = `Found ${answer.data.length} rows`;
            if (answer.date_range) {
                summary += ` (${answer.date_range.from} to ${answer.date_range.to})`;
            }
            return summary + ':\n' + formatTable(answer.data, answer.columns);
        }
        
        // If it has an answer field
        if (answer.answer) {
            return answer.answer;
        }
        
        if (answer.errors && answer.errors.length > 0) {
            return 'Errors:\n' + answer.errors.join('\n');
        }
        
        return JSON.stringify(answer, null, 2);
    }

    function formatToolCalls(toolCalls) {
        if (!toolCalls || !toolCalls.length) return '';
        
        let html = '<div style="margin-top: 10px; padding: 10px; background: var(--bg-tertiary); border-radius: 8px; font-size: 12px;">';
        html += '<strong>Tools used:</strong><br>';
        toolCalls.forEach(function(tc) {
            html += '<div style="margin: 5px 0; padding: 5px; background: var(--bg-secondary); border-radius: 4px;">';
            html += '<strong>' + escapeHtml(tc.tool) + '</strong>: ';
            if (tc.result) {
                if (tc.result.ok) {
                    html += '<span style="color: var(--success-color);">\u2713 Success</span>';
                    if (tc.result.term) html += ' - ' + escapeHtml(tc.result.term);
                    if (tc.result.count !== undefined) html += ' (' + tc.result.count + ' matches)';
                } else {
                    html += '<span style="color: var(--danger-color);">\u2717 ' + escapeHtml(tc.result.error || 'Failed') + '</span>';
                }
            } else if (tc.error) {
                html += '<span style="color: var(--danger-color);">\u2717 ' + escapeHtml(tc.error) + '</span>';
            }
            html += '</div>';
        });
        html += '</div>';
        return html;
    }

    async function ask() {
        const q = input.value.trim();
        if (!q) return;
        addMessage('user', q);
        input.value = '';
        const thinking = addThinking();
        try {
            const res = await frappe.call({
                method: 'gravures_custom.copilot.agents.copilot_ask',
                args: { question: q }
            });
            thinking.remove();
            const data = res.message;

            // Use summary if available, otherwise format answer
            let content = '';
            if (data.summary) {
                // Check if this is a job status response - if so, use the formatted answer directly
                if (isJobStatusResponse(data)) {
                    content = data.answer.replace(/\n/g, '<br>');
                } else {
                    content = data.summary;
                    // Add table details for non-job-status responses
                    if (data.data && data.data.length > 0) {
                        content += '\n\nDetails:\n' + formatTable(data.data, data.columns);
                    }
                }
            } else {
                content = formatAnswer(data.answer);
            }
            
            addMessage('copilot', content);
            
            // Show tool calls
            if (data.tool_calls && data.tool_calls.length > 0) {
                const toolDiv = document.createElement('div');
                toolDiv.style.maxWidth = '85%';
                toolDiv.style.alignSelf = 'flex-start';
                const bubble = document.createElement('div');
                bubble.style.padding = '12px 16px';
                bubble.style.borderRadius = '16px';
                bubble.style.background = 'var(--bg-tertiary)';
                bubble.style.border = '1px solid var(--border-color)';
                bubble.style.borderBottomLeftRadius = '4px';
                bubble.style.fontSize = '12px';
                bubble.innerHTML = formatToolCalls(data.tool_calls);
                toolDiv.appendChild(bubble);
                messages.appendChild(toolDiv);
                messages.scrollTop = messages.scrollHeight;
            }
        } catch (e) {
            thinking.remove();
            console.error("Copilot chat failed:", e);
            addMessage('copilot', '\u274C Error: ' + e.message);
        }
    }

    send.onclick = ask;
    input.onkeydown = (e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); ask(); } };
    input.focus();
}