// The logo as typed. It is drawn cell by cell, because fonts disagree about the width of these characters and would tear it apart.
const ART = `╔═╗ ╔═╗ ╔═╗
║ ╚═╝ ╚═╝ ║
║  ███████╝  █████╗ ███████╗████████╗███████╗██╗     ██╗      █████╗ ███╗   ██╗
║  ██╔════╝ ██╔══██╗██╔════╝╚══██╔══╝██╔════╝██║     ██║     ██╔══██╗████╗  ██║
║  ██║      ███████║███████╗   ██║   █████╗  ██║     ██║     ███████║██╔██╗ ██║
║  ██║      ██╔══██║╚════██║   ██║   ██╔══╝  ██║     ██║     ██╔══██║██║╚██╗██║
║  ███████╗ ██║  ██║███████║   ██║   ███████╗███████╗███████╗██║  ██║██║ ╚████║
╚═════════╝ ╚═╝  ╚═╝╚══════╝   ╚═╝   ╚══════╝╚══════╝╚══════╝╚═╝  ╚═╝╚═╝  ╚═══╝`.split("\n");

const W = 10, H = 20, COLUMNS = Math.max(...ART.map((l) => l.length));
// Double lines in a cell of 10 by 20: the outer stroke, then the inner one.
const corner = (left: boolean, up: boolean) => {
  const x = (n: number) => (left ? W - n : n), y = (n: number) => (up ? H - n : n);
  return [[3, 8], [7, 12]].map(([a, b]) => [[x(W), y(b)], [x(a), y(b)], [x(a), y(H)]]);
};
const LINES: Record<string, number[][][]> = {
  "═": [[[0, 8], [W, 8]], [[0, 12], [W, 12]]], "║": [[[3, 0], [3, H]], [[7, 0], [7, H]]],
  "╔": corner(false, false), "╗": corner(true, false), "╚": corner(false, true), "╝": corner(true, true),
};
let blocks = "", lines = "";
ART.forEach((text, row) => {
  for (const run of text.matchAll(/█+/g)) blocks += `M${run.index * W} ${row * H}h${run[0].length * W}v${H}h${-run[0].length * W}z`;
  [...text].forEach((c, col) => LINES[c]?.forEach((points) => { lines += "M" + points.map(([x, y]) => `${col * W + x} ${row * H + y}`).join("L"); }));
});

export const Logo = () => <div className="logo" role="img" aria-label="Castellan. Self-hosted intelligence.">
  <svg viewBox={`0 0 ${COLUMNS * W} ${ART.length * H}`} aria-hidden><path className="walls" d={lines} /><path className="blocks" d={blocks} /></svg>
  <p aria-hidden>Self-hosted intelligence</p>
</div>;
