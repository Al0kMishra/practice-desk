import { useState } from "react";

export interface Overlay {
  bbox: number[]; // normalised [x0, y0, x1, y1]
  tone: "hl" | "flag" | "hand" | "row" | "line";
  label?: string;
  onClick?: () => void;
}

// Renders a page image with normalised-coordinate overlays. Coordinates come from the
// extraction output, so a citation's bbox lands on the same spot of the rendered page.
export function PageViewer({ src, overlays, alt }: { src: string; overlays: Overlay[]; alt: string }) {
  const [loaded, setLoaded] = useState(false);
  const [zoom, setZoom] = useState(1);
  return (
    <div className="viewer">
      <div className="viewer-tools">
        <button className="btn ghost small" onClick={() => setZoom((z) => Math.max(0.6, z - 0.2))} aria-label="Zoom out">−</button>
        <span className="muted small">{Math.round(zoom * 100)}%</span>
        <button className="btn ghost small" onClick={() => setZoom((z) => Math.min(2.6, z + 0.2))} aria-label="Zoom in">+</button>
      </div>
      <div className="viewer-scroll">
        <div className="page-frame" style={{ width: `${zoom * 100}%` }}>
          <img src={src} alt={alt} onLoad={() => setLoaded(true)} className="page-img" />
          {loaded &&
            overlays.map((o, i) => (
              <div
                key={i}
                className={`ov ov-${o.tone}` + (o.onClick ? " clickable" : "")}
                title={o.label}
                onClick={o.onClick}
                style={{
                  left: `${o.bbox[0] * 100}%`,
                  top: `${o.bbox[1] * 100}%`,
                  width: `${Math.max(0.2, (o.bbox[2] - o.bbox[0]) * 100)}%`,
                  height: `${Math.max(0.2, (o.bbox[3] - o.bbox[1]) * 100)}%`,
                }}
              />
            ))}
        </div>
      </div>
    </div>
  );
}
