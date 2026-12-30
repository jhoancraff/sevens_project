import { useState } from 'react';
import CuentaDrawer from './CuentaDrawer';
import './CuentasPorCobrar.css';

export default function AnularIngresoModal({ ingreso, onClose, onAnulado }) {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [motivo, setMotivo] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function confirmar(event) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError('');
    const credencial = password;
    setPassword('');
    try {
      const csrf = document.cookie.split('; ').find((cookie) => cookie.startsWith('csrftoken='))?.slice(10) || '';
      const response = await fetch(`/api/contabilidad/ingresos-extra/${ingreso.id}/anular/`, {
        method: 'POST', credentials: 'include',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf },
        body: JSON.stringify({ username: username.trim(), password: credencial, motivo: motivo.trim() }),
      });
      const json = await response.json().catch(() => ({
        ok: false,
        message: response.status === 403
          ? 'El servidor rechazó la solicitud (403). Recarga la página. Si continúa, revisa la sesión y la configuración CSRF del servidor.'
          : 'El servidor devolvió una respuesta inválida. Inténtalo nuevamente.',
      }));
      if (!response.ok || !json.ok) throw new Error(json.message || 'No se pudo anular el ingreso.');
      onAnulado();
    } catch (err) {
      setError(err.message || 'No se pudo anular el ingreso.');
    } finally {
      setBusy(false);
    }
  }

  return <CuentaDrawer titulo="Anular ingreso parcial" contexto={`Ingreso #${ingreso.id} · ${ingreso.metodo_pago_nombre}`} onCerrar={onClose} ocupado={busy}>
    <form onSubmit={confirmar} style={{ display: 'grid', gap: 18, padding: 24 }}>
      <p>Autoriza con las credenciales de un superusuario activo. Se registrarán el solicitante, el autorizador, la fecha y el motivo. El ingreso dejará de sumar al saldo.</p>
      <label style={campo}>Motivo de anulación
        <textarea data-cc-foco value={motivo} onChange={(event) => setMotivo(event.target.value)} required maxLength={500} rows={3} style={input} disabled={busy} />
      </label>
      <label style={campo}>Usuario del superusuario
        <input value={username} onChange={(event) => setUsername(event.target.value)} required autoComplete="off" style={input} disabled={busy} />
      </label>
      <label style={campo}>Contraseña del superusuario
        <input type="password" value={password} onChange={(event) => setPassword(event.target.value)} required autoComplete="off" style={input} disabled={busy} />
      </label>
      {error && <p role="alert">{error}</p>}
      <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', justifyContent: 'flex-end' }}>
        <button className="cc-boton" type="button" disabled={busy} onClick={onClose}>Cancelar</button>
        <button className="cc-boton" type="submit" disabled={busy || !motivo.trim() || !username.trim() || !password}>{busy ? 'Anulando…' : 'Autorizar y anular'}</button>
      </div>
    </form>
  </CuentaDrawer>;
}

const campo = { display: 'grid', gap: 8 };
const input = { padding: 12, borderRadius: 8, border: '1px solid var(--vg-border, #777)', background: 'var(--vg-bg-card)', color: 'var(--vg-text-strong)', font: 'inherit', width: '100%', boxSizing: 'border-box' };
