export interface CanvasThemeColors {
  surfaceBg: string;
  lineCol: string;
  inkCol: string;
  inkMuted: string;
  accent: string;
  accentText: string;
  upCol: string;
  downCol: string;
}

export interface HiDpiCanvasContext {
  ctx: CanvasRenderingContext2D;
  w: number;
  h: number;
  dpr: number;
  colors: CanvasThemeColors;
}

/**
 * Configure a canvas for high-DPI rendering, reset its transform to avoid
 * stacked scaling across redraws, and snapshot the active CSS theme tokens.
 */
export function prepareHiDpiCanvas(
  canvas: HTMLCanvasElement,
  width: number,
  height: number,
  maxDpr = 2,
): HiDpiCanvasContext | null {
  const w = Math.floor(width);
  const h = Math.floor(height);
  if (!Number.isFinite(w) || !Number.isFinite(h) || w <= 0 || h <= 0) return null;

  const dpr = Math.min(maxDpr, (typeof window !== 'undefined' ? window.devicePixelRatio : 1) || 1);
  const targetW = Math.floor(w * dpr);
  const targetH = Math.floor(h * dpr);
  if (canvas.width !== targetW || canvas.height !== targetH) {
    canvas.width = targetW;
    canvas.height = targetH;
  }
  const ctx = canvas.getContext('2d');
  if (!ctx) return null;

  ctx.save();
  if (typeof ctx.setTransform === 'function') {
    ctx.setTransform(1, 0, 0, 1, 0, 0);
  }
  ctx.scale(dpr, dpr);

  const css = getComputedStyle(document.documentElement);
  const accent = css.getPropertyValue('--accent').trim() || '#C8F135';
  return {
    ctx,
    w,
    h,
    dpr,
    colors: {
      surfaceBg: css.getPropertyValue('--surface-sunk').trim() || '#0A0A0A',
      lineCol: css.getPropertyValue('--line').trim() || '#242424',
      inkCol: css.getPropertyValue('--ink').trim() || '#FFFFFF',
      inkMuted: css.getPropertyValue('--ink-muted').trim() || '#A3A3A3',
      accent,
      accentText: css.getPropertyValue('--accent-text').trim() || accent,
      upCol: css.getPropertyValue('--up').trim() || '#FF5252',
      downCol: css.getPropertyValue('--down').trim() || '#2EE59D',
    },
  };
}

export interface EquityDrawdownPoint {
  trade_date: string;
  benchmark_nav?: number | null;
  drawdown_pct: number;
}

export interface DrawEquityDrawdownOptions<T extends EquityDrawdownPoint> {
  canvas: HTMLCanvasElement;
  width: number;
  height: number;
  points: readonly T[];
  getNav: (point: T) => number;
  hoverIdx: number | null;
  minPoints: number;
  padL: number;
  ddRatio: number;
  ddMinH: number;
  navMinH: number;
  flatPad?: number;
  showBaseline?: boolean;
}

/** Draw the shared NAV curve, optional benchmark dashed line, drawdown area, and crosshair. */
export function drawEquityDrawdownChart<T extends EquityDrawdownPoint>({
  canvas,
  width,
  height,
  points,
  getNav,
  hoverIdx,
  minPoints,
  padL,
  ddRatio,
  ddMinH,
  navMinH,
  flatPad,
  showBaseline = false,
}: DrawEquityDrawdownOptions<T>): void {
  const ready = prepareHiDpiCanvas(canvas, width, height);
  if (!ready) return;
  const { ctx, w, h, colors } = ready;
  const { surfaceBg, lineCol, inkMuted, accent, accentText, downCol } = colors;

  try {
    ctx.fillStyle = surfaceBg;
    ctx.fillRect(0, 0, w, h);

    if (points.length < minPoints) return;

    const padR = 16;
    const padT = 36;
    const padB = 22;
    const ddH = Math.max(ddMinH, Math.floor((h - padT - padB) * ddRatio));
    const navH = Math.max(navMinH, h - padT - padB - ddH - 12);
    const plotW = Math.max(40, w - padL - padR);

    const navVals = points.map(getNav).filter((v) => Number.isFinite(v));
    const benchVals = points
      .map((p) => p.benchmark_nav)
      .filter((v): v is number => typeof v === 'number' && Number.isFinite(v));
    const allNav = navVals.concat(benchVals);
    let minNav = allNav.length > 0 ? Math.min(...allNav, 1.0) : 0.97;
    let maxNav = allNav.length > 0 ? Math.max(...allNav, 1.0) : 1.03;
    if (flatPad !== undefined) {
      if (Math.abs(maxNav - minNav) < 0.01) {
        minNav -= flatPad;
        maxNav += flatPad;
      } else {
        const span = maxNav - minNav;
        minNav -= span * 0.08;
        maxNav += span * 0.08;
      }
    } else {
      const span = Math.max(0.02, maxNav - minNav);
      minNav -= span * 0.08;
      maxNav += span * 0.08;
    }

    const xOf = (idx: number) =>
      points.length === 1 ? padL + plotW * 0.5 : padL + (idx / (points.length - 1)) * plotW;
    const yNav = (val: number) => padT + navH - ((val - minNav) / (maxNav - minNav)) * navH;

    ctx.strokeStyle = lineCol;
    ctx.lineWidth = 1;
    ctx.font = '11px "JetBrains Mono", monospace';
    ctx.fillStyle = inkMuted;
    for (let i = 0; i <= 3; i++) {
      const frac = i / 3;
      const y = padT + frac * navH;
      const val = maxNav - frac * (maxNav - minNav);
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(w - padR, y);
      ctx.stroke();
      ctx.fillText(val.toFixed(2), 6, y + 4);
    }

    if (showBaseline) {
      const yBase = yNav(1.0);
      if (yBase >= padT && yBase <= padT + navH) {
        ctx.save();
        ctx.setLineDash([4, 4]);
        ctx.strokeStyle = inkMuted;
        ctx.beginPath();
        ctx.moveTo(padL, yBase);
        ctx.lineTo(w - padR, yBase);
        ctx.stroke();
        ctx.restore();
      }
    }

    if (points.some((p) => p.benchmark_nav != null)) {
      ctx.save();
      ctx.strokeStyle = inkMuted;
      ctx.lineWidth = 1.5;
      ctx.setLineDash([5, 4]);
      ctx.beginPath();
      let started = false;
      points.forEach((pt, i) => {
        if (pt.benchmark_nav == null || !Number.isFinite(pt.benchmark_nav)) {
          started = false;
          return;
        }
        const x = xOf(i);
        const y = yNav(pt.benchmark_nav);
        if (!started) {
          ctx.moveTo(x, y);
          started = true;
        } else {
          ctx.lineTo(x, y);
        }
      });
      ctx.stroke();
      ctx.restore();
    }

    ctx.strokeStyle = accent;
    ctx.lineWidth = 2.2;
    ctx.beginPath();
    let navStarted = false;
    points.forEach((pt, i) => {
      const val = getNav(pt);
      if (!Number.isFinite(val)) {
        navStarted = false;
        return;
      }
      const x = xOf(i);
      const y = yNav(val);
      if (!navStarted) {
        ctx.moveTo(x, y);
        navStarted = true;
      } else {
        ctx.lineTo(x, y);
      }
    });
    ctx.stroke();

    const ddTop = padT + navH + 12;
    const ddVals = points.map((p) => p.drawdown_pct).filter((v) => Number.isFinite(v));
    const minDd = Math.min(-1.0, ...ddVals);
    ctx.strokeStyle = lineCol;
    ctx.beginPath();
    ctx.moveTo(padL, ddTop);
    ctx.lineTo(w - padR, ddTop);
    ctx.stroke();
    ctx.fillStyle = inkMuted;
    ctx.fillText(`${minDd.toFixed(1)}%`, 6, ddTop + ddH - 2);

    ctx.fillStyle = downCol;
    ctx.globalAlpha = 0.28;
    ctx.beginPath();
    ctx.moveTo(xOf(0), ddTop);
    points.forEach((pt, i) => {
      const ratio = Math.min(1, Math.max(0, Math.abs(pt.drawdown_pct) / Math.abs(minDd)));
      ctx.lineTo(xOf(i), ddTop + ratio * ddH);
    });
    ctx.lineTo(xOf(points.length - 1), ddTop);
    ctx.closePath();
    ctx.fill();
    ctx.globalAlpha = 1;

    ctx.fillStyle = inkMuted;
    ctx.fillText(points[0].trade_date, padL, h - 5);
    const endDate = points[points.length - 1].trade_date;
    ctx.fillText(endDate, Math.max(padL + 60, w - padR - endDate.length * 6.8), h - 5);

    if (hoverIdx !== null && points[hoverIdx]) {
      const hx = xOf(hoverIdx);
      const hy = yNav(getNav(points[hoverIdx]));
      ctx.strokeStyle = accentText;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(hx, padT);
      ctx.lineTo(hx, ddTop + ddH);
      ctx.stroke();
      ctx.fillStyle = accent;
      ctx.beginPath();
      ctx.arc(hx, hy, 3.6, 0, Math.PI * 2);
      ctx.fill();
    }
  } finally {
    ctx.restore();
  }
}
