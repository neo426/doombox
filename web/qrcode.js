/* Compact ISO-18004 QR Code SVG generator (Byte mode, ECC Level L, Versions 1-4, zero external dependencies). */
(() => {
  "use strict";

  // Version params for ECC Level L (single RS block for versions 1..4):
  // [size, totalDataBytes, ecBytesPerBlock, alignCenter]
  const VERSIONS = [
    null,
    [21, 19, 7, 0],
    [25, 34, 10, 18],
    [29, 55, 15, 22],
    [33, 80, 20, 26],
  ];

  // GF(256) with primitive polynomial 0x11D
  const EXP = new Uint8Array(512);
  const LOG = new Uint8Array(256);
  {
    let x = 1;
    for (let i = 0; i < 255; i++) {
      EXP[i] = x;
      LOG[x] = i;
      x = x << 1;
      if (x & 0x100) x ^= 0x11d;
    }
    for (let i = 255; i < 512; i++) EXP[i] = EXP[i - 255];
  }

  function gfMul(a, b) {
    if (a === 0 || b === 0) return 0;
    return EXP[LOG[a] + LOG[b]];
  }

  function rsGenerator(degree) {
    let poly = [1];
    for (let i = 0; i < degree; i++) {
      const next = new Array(poly.length + 1).fill(0);
      const factor = EXP[i];
      for (let j = 0; j < poly.length; j++) {
        next[j] ^= poly[j];
        next[j + 1] ^= gfMul(poly[j], factor);
      }
      poly = next;
    }
    return poly;
  }

  function rsCompute(data, ecCount) {
    const gen = rsGenerator(ecCount);
    const rem = new Uint8Array(ecCount);
    for (let i = 0; i < data.length; i++) {
      const factor = data[i] ^ rem[0];
      for (let j = 0; j < ecCount - 1; j++) rem[j] = rem[j + 1];
      rem[ecCount - 1] = 0;
      for (let j = 0; j < ecCount; j++) {
        rem[j] ^= gfMul(gen[j + 1], factor);
      }
    }
    return rem;
  }

  function encodeBits(bytes, dataCap) {
    const bits = [];
    const push = (val, len) => {
      for (let i = len - 1; i >= 0; i--) bits.push((val >> i) & 1);
    };
    push(0b0100, 4); // Byte mode
    push(bytes.length, 8);
    for (const b of bytes) push(b, 8);
    const maxBits = dataCap * 8;
    const term = Math.min(4, maxBits - bits.length);
    push(0, term);
    while (bits.length % 8 !== 0) bits.push(0);
    const out = new Uint8Array(dataCap);
    for (let i = 0; i < bits.length / 8; i++) {
      let v = 0;
      for (let j = 0; j < 8; j++) v = (v << 1) | bits[i * 8 + j];
      out[i] = v;
    }
    let padIdx = 0;
    const pads = [0xec, 0x11];
    for (let i = bits.length / 8; i < dataCap; i++) {
      out[i] = pads[padIdx++ & 1];
    }
    return out;
  }

  function buildMatrix(text) {
    const bytes = new TextEncoder().encode(text);
    let ver = 1;
    while (ver <= 4 && bytes.length + 2 > VERSIONS[ver][1]) ver++;
    if (ver > 4) return null;

    const [size, dataCap, ecCount, alignPos] = VERSIONS[ver];
    const data = encodeBits(bytes, dataCap);
    const ec = rsCompute(data, ecCount);
    const codewords = new Uint8Array(data.length + ec.length);
    codewords.set(data, 0);
    codewords.set(ec, data.length);

    const grid = Array.from({ length: size }, () => new Int8Array(size)); // 0=empty, 1=dark, -1=light
    const isFunc = Array.from({ length: size }, () => new Uint8Array(size));

    const setMod = (r, c, dark, fn = true) => {
      if (r < 0 || c < 0 || r >= size || c >= size) return;
      grid[r][c] = dark ? 1 : -1;
      if (fn) isFunc[r][c] = 1;
    };

    const drawFinder = (r0, c0) => {
      for (let dr = -1; dr <= 7; dr++) {
        for (let dc = -1; dc <= 7; dc++) {
          const r = r0 + dr;
          const c = c0 + dc;
          if (r < 0 || c < 0 || r >= size || c >= size) continue;
          const inOuter = dr >= 0 && dr <= 6 && dc >= 0 && dc <= 6;
          const isBorder = dr === 0 || dr === 6 || dc === 0 || dc === 6;
          const isCore = dr >= 2 && dr <= 4 && dc >= 2 && dc <= 4;
          setMod(r, c, inOuter && (isBorder || isCore), true);
        }
      }
    };

    drawFinder(0, 0);
    drawFinder(0, size - 7);
    drawFinder(size - 7, 0);

    // Timing patterns
    for (let i = 8; i < size - 8; i++) {
      setMod(6, i, i % 2 === 0, true);
      setMod(i, 6, i % 2 === 0, true);
    }

    // Alignment pattern (versions 2..4)
    if (alignPos > 0) {
      for (let dr = -2; dr <= 2; dr++) {
        for (let dc = -2; dc <= 2; dc++) {
          const d = Math.max(Math.abs(dr), Math.abs(dc));
          setMod(alignPos + dr, alignPos + dc, d !== 1, true);
        }
      }
    }

    // Reserve format info strips + dark module
    for (let i = 0; i <= 8; i++) {
      if (i !== 6) {
        isFunc[8][i] = 1;
        isFunc[i][8] = 1;
      }
    }
    for (let i = 0; i < 8; i++) {
      isFunc[8][size - 1 - i] = 1;
      isFunc[size - 1 - i][8] = 1;
    }
    setMod(size - 8, 8, true, true);

    // Place data bits with mask pattern 0 ((r + c) % 2 === 0)
    let bitIdx = 0;
    const totalBits = codewords.length * 8;
    let upward = true;
    for (let right = size - 1; right >= 1; right -= 2) {
      if (right === 6) right = 5;
      for (let step = 0; step < size; step++) {
        const r = upward ? size - 1 - step : step;
        for (let j = 0; j < 2; j++) {
          const c = right - j;
          if (isFunc[r][c]) continue;
          let dark = false;
          if (bitIdx < totalBits) {
            dark = Boolean((codewords[bitIdx >> 3] >> (7 - (bitIdx & 7))) & 1);
            bitIdx++;
          }
          if ((r + c) % 2 === 0) dark = !dark;
          grid[r][c] = dark ? 1 : -1;
        }
      }
      upward = !upward;
    }

    // Format bits for ECC Level L (01) + Mask 0 (000) -> 01000 -> precomputed BCH + XOR 0x5412 = 0x77C4
    const fmt = 0x77c4;
    const fmtBit = (i) => Boolean((fmt >> i) & 1);
    const coords1 = [
      [8, 0], [8, 1], [8, 2], [8, 3], [8, 4], [8, 5], [8, 7], [8, 8],
      [7, 8], [5, 8], [4, 8], [3, 8], [2, 8], [1, 8], [0, 8],
    ];
    for (let i = 0; i < 15; i++) {
      const dark = fmtBit(14 - i);
      grid[coords1[i][0]][coords1[i][1]] = dark ? 1 : -1;
      if (i < 7) {
        grid[size - 1 - i][8] = dark ? 1 : -1;
      } else {
        grid[8][size - 15 + i] = dark ? 1 : -1;
      }
    }

    return grid;
  }

  function renderQrSvg(text, darkColor = "#14161B", lightColor = "#F7F3ED") {
    const grid = buildMatrix(text);
    if (!grid) return "";
    const n = grid.length;
    const quiet = 2;
    const total = n + quiet * 2;
    let rects = "";
    for (let r = 0; r < n; r++) {
      for (let c = 0; c < n; c++) {
        if (grid[r][c] === 1) {
          rects += `<rect x="${c + quiet}" y="${r + quiet}" width="1" height="1"/>`;
        }
      }
    }
    return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${total} ${total}" shape-rendering="crispEdges"><rect width="${total}" height="${total}" fill="${lightColor}"/><g fill="${darkColor}">${rects}</g></svg>`;
  }

  window.renderDoomBoxQR = renderQrSvg;
})();
