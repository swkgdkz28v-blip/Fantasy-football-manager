/* Fantasy Manager — auth.js
   Passkey sign-in (Face ID / Touch ID / device PIN), invite-only sign-up, recovery codes, and the
   account section in Settings. AuthGate wraps the app: until you're signed in, it shows the sign-in screen.
   When the server has no database (local runs), accounts are off and the app opens as before. */

// ── WebAuthn helpers: the server sends/expects base64url strings; the browser API uses ArrayBuffers ──
const b64uToBuf = s => { s = s.replace(/-/g, '+').replace(/_/g, '/'); while (s.length % 4) s += '=';
  const bin = atob(s); const a = new Uint8Array(bin.length); for (let i = 0; i < bin.length; i++) a[i] = bin.charCodeAt(i); return a.buffer; };
const bufToB64u = b => { const a = new Uint8Array(b); let s = ''; for (let i = 0; i < a.length; i++) s += String.fromCharCode(a[i]);
  return btoa(s).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, ''); };
const passkeysSupported = () => !!(window.PublicKeyCredential && navigator.credentials && navigator.credentials.create);

async function authPost(path, body) {
  const r = await fetch(`/auth${path}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'same-origin', body: JSON.stringify(body || {}) });
  let d = {}; try { d = await r.json(); } catch (_) {}
  if (!r.ok) throw new Error(d.detail || `Server error ${r.status}`);
  return d;
}

async function createPasskey(options) {
  const o = { ...options, challenge: b64uToBuf(options.challenge), user: { ...options.user, id: b64uToBuf(options.user.id) },
    excludeCredentials: (options.excludeCredentials || []).map(c => ({ ...c, id: b64uToBuf(c.id) })) };
  const cred = await navigator.credentials.create({ publicKey: o });
  const r = cred.response;
  return { id: cred.id, rawId: bufToB64u(cred.rawId), type: cred.type, authenticatorAttachment: cred.authenticatorAttachment || undefined,
    clientExtensionResults: cred.getClientExtensionResults ? cred.getClientExtensionResults() : {},
    response: { clientDataJSON: bufToB64u(r.clientDataJSON), attestationObject: bufToB64u(r.attestationObject),
      transports: r.getTransports ? r.getTransports() : [] } };
}

async function usePasskey(options) {
  const o = { ...options, challenge: b64uToBuf(options.challenge), allowCredentials: (options.allowCredentials || []).map(c => ({ ...c, id: b64uToBuf(c.id) })) };
  const cred = await navigator.credentials.get({ publicKey: o });
  const r = cred.response;
  return { id: cred.id, rawId: bufToB64u(cred.rawId), type: cred.type, authenticatorAttachment: cred.authenticatorAttachment || undefined,
    clientExtensionResults: cred.getClientExtensionResults ? cred.getClientExtensionResults() : {},
    response: { clientDataJSON: bufToB64u(r.clientDataJSON), authenticatorData: bufToB64u(r.authenticatorData),
      signature: bufToB64u(r.signature), userHandle: r.userHandle ? bufToB64u(r.userHandle) : null } };
}

const niceErr = err => (err && (err.name === 'NotAllowedError' || err.name === 'AbortError')) ? 'Cancelled — try again when ready.' : (err && err.message) || 'Something went wrong.';

function RecoveryCodes({ codes, onDone }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => { try { await navigator.clipboard.writeText(codes.join('\n')); setCopied(true); } catch (_) {} };
  return e('div', { className: 'welcome', style: { maxWidth: 460, margin: '0 auto' } },
    e('h1', null, 'Save these codes'),
    e('p', null, 'If you ever lose your devices, each code signs you in once. Keep them somewhere safe, like your password manager or Notes.'),
    e('div', { className: 'card', style: { textAlign: 'left', fontFamily: 'ui-monospace, Menlo, monospace', fontSize: 16, lineHeight: 1.9, display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '0 16px' } },
      codes.map(c => e('span', { key: c }, c))),
    e('div', { style: { display: 'flex', gap: 8, justifyContent: 'center', marginTop: 12 } },
      e('button', { className: 'secondary', onClick: copy }, copied ? '✓ Copied' : 'Copy codes'),
      e('button', { className: 'primary', onClick: onDone }, 'I saved them')));
}

function SignIn({ status, onSignedIn }) {
  const [mode, setMode] = useState(status.setup_needed ? 'create' : 'signin');   // signin | create | recover
  const [invite, setInvite] = useState(''), [name, setName] = useState(''), [code, setCode] = useState('');
  const [busy, setBusy] = useState(false), [err, setErr] = useState(''), [codes, setCodes] = useState(null);
  if (codes) return e(RecoveryCodes, { codes, onDone: onSignedIn });
  const go = async fn => { setErr(''); setBusy(true); try { await fn(); } catch (ex) { setErr(niceErr(ex)); } setBusy(false); };
  const signIn = () => go(async () => {
    const { challenge_id, options } = await authPost('/login/options');
    const credential = await usePasskey(options);
    await authPost('/login/verify', { challenge_id, credential });
    onSignedIn();
  });
  const create = () => go(async () => {
    if (!invite.trim()) throw new Error(status.setup_needed ? 'Enter the setup code.' : 'Enter your invite code.');
    if (!name.trim()) throw new Error('Enter your name.');
    const { challenge_id, options } = await authPost('/register/options', { invite, name });
    const credential = await createPasskey(options);
    const res = await authPost('/register/verify', { challenge_id, credential });
    setCodes(res.recovery_codes);
  });
  const recover = () => go(async () => { await authPost('/recover', { code }); onSignedIn({ addPasskey: true }); });
  const tab = (m, label) => e('button', { className: `pill${mode === m ? ' on' : ''}`, onClick: () => { setMode(m); setErr(''); } }, label);
  return e('div', { className: 'welcome', style: { maxWidth: 460, margin: '0 auto' } },
    e('h1', null, 'Fantasy Manager'),
    e('p', null, status.setup_needed ? 'First time setup: create the admin account with your setup code.' : 'Sign in with your passkey — Face ID or Touch ID on this device.'),
    !passkeysSupported() && e(Alert, { type: 'error', title: 'Passkeys aren’t available in this browser' }, e('p', null, 'Open the app in Safari on iPhone/iPad, or a current Chrome/Edge.')),
    e('div', { style: { display: 'flex', gap: 6, justifyContent: 'center', marginBottom: 14 } },
      !status.setup_needed && tab('signin', 'Sign in'), tab('create', status.setup_needed ? 'Set up' : 'Create account'), !status.setup_needed && tab('recover', 'Recovery code')),
    mode === 'signin' && e('div', { className: 'ask' },
      e('button', { className: 'primary', style: { width: '100%' }, disabled: busy, onClick: signIn }, busy ? 'Waiting for your passkey…' : '🔑 Sign in with passkey'),
      e('div', { className: 'sheet-note', style: { textAlign: 'center' } }, 'New here? You need an invite code from the admin — tap Create account.')),
    mode === 'create' && e('div', { className: 'ask' },
      e('label', { htmlFor: 'inv' }, status.setup_needed ? 'Setup code' : 'Invite code'),
      e('input', { id: 'inv', className: 'field', value: invite, onChange: ev => setInvite(ev.target.value), autoCapitalize: 'characters', autoComplete: 'off', placeholder: 'XXXX-XXXX-XXXX', style: { width: '100%', marginBottom: 10 } }),
      e('label', { htmlFor: 'nm' }, 'Your name'),
      e('input', { id: 'nm', className: 'field', value: name, onChange: ev => setName(ev.target.value), autoComplete: 'name', placeholder: 'e.g. Matt', style: { width: '100%', marginBottom: 12 } }),
      e('button', { className: 'primary', style: { width: '100%' }, disabled: busy, onClick: create }, busy ? 'Waiting for your passkey…' : 'Create account with passkey'),
      e('div', { className: 'sheet-note' }, 'Your device saves a passkey (it syncs through iCloud Keychain). No password to remember.')),
    mode === 'recover' && e('div', { className: 'ask' },
      e('label', { htmlFor: 'rc' }, 'Recovery code'),
      e('input', { id: 'rc', className: 'field', value: code, onChange: ev => setCode(ev.target.value), autoCapitalize: 'characters', autoComplete: 'off', placeholder: 'XXXX-XXXX-XXXX', style: { width: '100%', marginBottom: 12 } }),
      e('button', { className: 'primary', style: { width: '100%' }, disabled: busy, onClick: recover }, busy ? 'Checking…' : 'Sign in with recovery code'),
      e('div', { className: 'sheet-note' }, 'Each code works once. After signing in, add a passkey on this device from Settings.')),
    err && e('div', { role: 'alert', style: { color: 'var(--accent2)', fontSize: 14, fontWeight: 600, marginTop: 8 } }, err));
}

// Settings → Account (name, passkeys, recovery codes, sign out, invites for the admin)
function AccountSection() {
  const [st, setSt] = useState(null), [msg, setMsg] = useState(''), [inv, setInv] = useState(null), [newCode, setNewCode] = useState(null), [codes, setCodes] = useState(null), [note, setNote] = useState('');
  const load = async () => { try { const r = await fetch('/auth/status', { credentials: 'same-origin' }); setSt(await r.json()); } catch (_) {} };
  const loadInv = async () => { try { const r = await fetch('/auth/invites', { credentials: 'same-origin' }); if (r.ok) setInv(await r.json()); } catch (_) {} };
  useEffect(() => { load(); }, []);
  useEffect(() => { if (st && st.user && st.user.is_admin) loadInv(); }, [st && st.user && st.user.is_admin]);
  if (!st || !st.accounts || !st.user) return null;
  const addPasskey = async () => { setMsg(''); try { const { challenge_id, options } = await authPost('/passkeys/options'); const credential = await createPasskey(options);
    await authPost('/passkeys/verify', { challenge_id, credential }); setMsg('✓ Passkey added on this device'); load(); } catch (ex) { setMsg(niceErr(ex)); } };
  const signOut = async () => {
    try { await Sync.push(); } catch (_) {}
    try { await authPost('/logout'); } catch (_) {}
    // your saved data lives in your account now: clear this device's copy so the next person starts clean
    try { Object.keys(localStorage).filter(k => k.startsWith('ff.') && k !== 'ff.tab').forEach(k => localStorage.removeItem(k)); } catch (_) {}
    window.location.reload(); };
  const makeInvite = async () => { try { const r = await authPost('/invites', { note }); setNewCode(r.code); setNote(''); loadInv(); } catch (ex) { setMsg(niceErr(ex)); } };
  const newCodes = async () => { if (!confirm('Make 10 new recovery codes? Your old ones stop working.')) return; try { setCodes((await authPost('/recovery/new')).recovery_codes); load(); } catch (ex) { setMsg(niceErr(ex)); } };
  const btn = { padding: '8px 12px', fontSize: 13, fontWeight: 700, borderRadius: 8, border: '1px solid var(--border)', background: 'var(--surface)', color: 'var(--text)', minHeight: 40 };
  return e('div', { className: 'sheet-section' },
    e('div', { style: { fontSize: 13, fontWeight: 700, marginBottom: 6 } }, '👤 Account'),
    e('div', { style: { fontSize: 14 } }, st.user.name, st.user.is_admin && e('span', { style: { fontSize: 11, fontWeight: 800, color: 'var(--accent4)', marginLeft: 6 } }, 'ADMIN')),
    e('div', { className: 'sheet-note', style: { marginTop: 2 } }, `${st.passkeys} passkey${st.passkeys === 1 ? '' : 's'} · ${st.recovery_left} recovery code${st.recovery_left === 1 ? '' : 's'} left`),
    e('div', { style: { display: 'flex', gap: 8, flexWrap: 'wrap', marginTop: 8 } },
      e('button', { style: btn, onClick: addPasskey }, 'Add passkey on this device'),
      e('button', { style: btn, onClick: newCodes }, 'New recovery codes'),
      e('button', { style: { ...btn, color: 'var(--accent2)' }, onClick: signOut }, 'Sign out')),
    codes && e('div', { className: 'card', style: { marginTop: 8, fontFamily: 'ui-monospace, Menlo, monospace', fontSize: 14, lineHeight: 1.8 } }, codes.join('  ·  ')),
    msg && e('div', { className: 'sheet-note' }, msg),
    st.user.is_admin && e('div', { style: { marginTop: 14 } },
      e('div', { style: { fontSize: 13, fontWeight: 700, marginBottom: 6 } }, `✉️ Invites${inv ? ` · ${inv.users} account${inv.users === 1 ? '' : 's'}` : ''}`),
      e('div', { style: { display: 'flex', gap: 8 } },
        e('input', { className: 'field', value: note, onChange: ev => setNote(ev.target.value), placeholder: 'Who is it for? (optional)', style: { padding: '8px 10px', fontSize: 16 } }),
        e('button', { style: btn, onClick: makeInvite }, 'New invite')),
      newCode && e('div', { className: 'card', style: { marginTop: 8, display: 'flex', alignItems: 'center', gap: 10 } },
        e('span', { style: { fontFamily: 'ui-monospace, Menlo, monospace', fontSize: 18, fontWeight: 700, flex: 1 } }, newCode),
        e('button', { style: btn, onClick: () => { try { navigator.clipboard.writeText(`Join my Fantasy Manager: ${location.origin}  Invite code: ${newCode}`); setMsg('✓ Invite copied'); } catch (_) {} } }, 'Copy')),
      inv && inv.invites.length > 0 && e('div', { style: { marginTop: 8 } }, inv.invites.slice(0, 12).map(i => e('div', { key: i.code, style: { display: 'flex', gap: 8, fontSize: 12, padding: '5px 0', borderBottom: '1px solid var(--border)' } },
        e('span', { style: { fontFamily: 'ui-monospace, Menlo, monospace', flex: 1 } }, i.code),
        e('span', { style: { color: 'var(--text3)' } }, i.note || ''),
        e('span', { style: { fontWeight: 700, color: i.used_by_name ? 'var(--accent)' : 'var(--text3)' } }, i.used_by_name ? `used by ${i.used_by_name}` : 'unused'))))));
}

// Wraps the app: sign-in first (when accounts are on); keeps the Sleeper username on the account
function AuthGate() {
  const [status, setStatus] = useState(null), [err, setErr] = useState('');
  const check = async () => {
    try {
      const r = await fetch('/auth/status', { credentials: 'same-origin' });
      const s = await r.json();
      if (s.signed_in && s.user) {
        const local = (store.get('username', '') || '').trim();
        if (s.user.sleeper_username) { if (local.toLowerCase() !== s.user.sleeper_username.toLowerCase()) store.set('username', s.user.sleeper_username); }
        else if (local) { authPost('/me', { sleeper_username: local }).catch(() => {}); }
        if (!Sync.on) { Sync.start(); await Promise.race([new Promise(r => { const w = () => Sync.pulling ? setTimeout(w, 50) : r(); setTimeout(w, 20); }), new Promise(r => setTimeout(r, 3000))]); }
      }
      setStatus(s);
    } catch (ex) { setErr('Can’t reach the server. Check your connection and reload.'); }
  };
  useEffect(() => { check(); const f = () => check(); window.addEventListener('ffm-signed-out', f); return () => window.removeEventListener('ffm-signed-out', f); }, []);
  if (err) return e('div', { className: 'welcome', style: { maxWidth: 460, margin: '0 auto' } }, e('h1', null, 'Fantasy Manager'), e('p', null, err));
  if (!status) return e(Loading, { message: 'Starting…' });
  if (status.accounts && !status.signed_in) return e(SignIn, { status, onSignedIn: () => check() });
  return e(App);
}
