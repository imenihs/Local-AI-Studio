'use strict';
// 招待を受ける画面（§90）。リンクの値は # の後ろにあり、URLとしては送られない。
(() => {
    const $ = id => document.getElementById(id);
    const token = location.hash.slice(1);
    const roles = {admin: '管理者', operator: '開発者', developer: '開発専用', chat: 'チャット利用者'};
    async function post(path, body) {
        let response;
        try {
            response = await fetch(path, {method: 'POST', headers: {'Content-Type': 'application/json'},
                body: JSON.stringify(body), credentials: 'omit'});
        } catch { throw Error('サーバーに接続できません。通信を確かめて、もう一度押してください'); }
        const data = await response.json().catch(() => null);
        if (!response.ok) throw Object.assign(Error(data?.detail || 'サーバーが応答できません（' + response.status + '）'), {status: response.status});
        if (!data) throw Error('サーバーの応答を読み取れませんでした');
        return data;
    }
    function closed(message) {
        $('form').hidden = true;
        $('lead').textContent = message;
    }
    async function check() {
        if (!token) { closed('招待リンクの一部が欠けています。届いたリンクの全体を開いてください。'); return; }
        try {
            const invite = await post('invite/check', {token});
            $('lead').textContent = '「' + (roles[invite.role] || invite.role) + '」として登録します。ユーザー名とパスワードを決めてください。';
            $('form').hidden = false;
            $('username').focus();
        } catch (e) { closed('招待を確認できませんでした: ' + e.message + '。'); }
    }
    $('form').onsubmit = async event => {
        event.preventDefault();
        const error = $('error');
        const fail = message => { error.textContent = message; error.hidden = false; error.focus(); };
        error.hidden = true;
        if ($('password').value !== $('again').value) { fail('確認のパスワードが違います。'); return; }
        $('submit').disabled = true;
        try {
            const user = await post('invite/accept', {token, username: $('username').value, password: $('password').value});
            $('password').value = $('again').value = '';
            // 使い終えたリンクを、履歴とアドレス欄から外す。
            history.replaceState(null, '', location.pathname);
            closed('「' + user.username + '」を登録しました。決めたパスワードでログインしてください。');
            $('open').hidden = false;
            $('open').focus();
        } catch (e) {
            if (e.status === 410) closed('登録できませんでした: ' + e.message + '。');
            else fail('登録できませんでした: ' + e.message + '。');
        } finally { $('submit').disabled = false; }
    };
    addEventListener('hashchange', () => location.reload());
    check();
})();
