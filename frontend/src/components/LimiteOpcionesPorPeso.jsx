export default function LimiteOpcionesPorPeso({ grupo, onChange, rowStyle, inputStyle, labelStyle }) {
  return (
    <div style={rowStyle}>
      <label>
        <span style={labelStyle}>Desde este peso (g)</span>
        <input
          type="number"
          min="1"
          step="1"
          placeholder="750"
          value={grupo.pesoMinimoSelecciones}
          onChange={(event) => onChange('pesoMinimoSelecciones', event.target.value)}
          style={inputStyle}
        />
      </label>
      <label>
        <span style={labelStyle}>Máximo desde ese peso</span>
        <input
          type="number"
          min="1"
          max="32767"
          step="1"
          placeholder="4"
          value={grupo.maximoSeleccionesDesdePeso}
          onChange={(event) => onChange('maximoSeleccionesDesdePeso', event.target.value)}
          style={inputStyle}
        />
      </label>
    </div>
  );
}
