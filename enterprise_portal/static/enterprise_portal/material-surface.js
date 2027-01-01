// The four corners are consecutive points on a single visible face of the ribbon.
// Remap destination pixel centres to the swatch, avoiding holes on sloping edges.
(() => {
  "use strict";
  function validFace(points) {
    if (points.length !== 4 || points.some(p => !Number.isFinite(p.x) || !Number.isFinite(p.y))) return false;
    return points.every((a, i) => {
      const b = points[(i+1)%4], c = points[(i+2)%4];
      return (b.x-a.x)*(c.y-b.y) - (b.y-a.y)*(c.x-b.x) > 1;
    });
  }

  function inverse([a, b, c, d]) {
    // Square to quadrilateral. The last row controls perspective foreshortening.
    const x = b.x-c.x, y = b.y-c.y, s = d.x-c.x, t = d.y-c.y;
    const dx = a.x-b.x+c.x-d.x, dy = a.y-b.y+c.y-d.y;
    const det = x*t-y*s;
    const g = (dx*t-dy*s)/det, h = (x*dy-y*dx)/det;
    const m = b.x-a.x+g*b.x, n = d.x-a.x+h*d.x;
    const p = b.y-a.y+g*b.y, q = d.y-a.y+h*d.y;
    // The common determinant cancels in the final division.
    return [q-a.y*h, a.x*h-n, n*a.y-a.x*q,
            a.y*g-p, m-a.x*g, a.x*p-m*a.y,
            p*h-q*g, n*g-m*h, m*q-n*p];
  }

  function luminance(data, i) {
    return data[i]*0.2126 + data[i+1]*0.7152 + data[i+2]*0.0722;
  }

  function bounds(base, points) {
    if (!validFace(points)) throw new RangeError("invalid face");
    const xs = points.map(v => v.x), ys = points.map(v => v.y);
    const left = Math.max(0, Math.floor(Math.min(...xs)));
    const top = Math.max(0, Math.floor(Math.min(...ys)));
    const endX = Math.min(base.width, Math.ceil(Math.max(...xs)));
    const endY = Math.min(base.height, Math.ceil(Math.max(...ys)));
    return { left, top, endX, endY };
  }

  // Explicit operator selections only. Keep boundary pixel centres as well as the interior.
  function protectedPixels(base, faces) {
    if (!faces?.length) return null;
    const mask = new Uint8Array(base.width * base.height);
    for (const points of faces) {
      const { left, top, endX, endY } = bounds(base, points);
      for (let y=top; y<endY; y++) {
        pixel: for (let x=left; x<endX; x++) {
          for (let i=0; i<4; i++) {
            const p = points[i], q = points[(i+1)%4];
            if ((q.x-p.x)*(y+.5-p.y) < (q.y-p.y)*(x+.5-p.x)) continue pixel;
          }
          mask[y*base.width+x] = 1;
        }
      }
    }
    return mask;
  }

  function layFace(base, swatch, output, points, repeatX, repeatY, strength, mask) {
    const { left, top, endX, endY } = bounds(base, points);
    const [a,b,c,d,e,f,g,h,k] = inverse(points);
    const {data: pattern, width: w, height} = swatch;
    const src = base.data, dst = output.data;
    let sum = 0, coverage = 0, visible = false;
    // Determine the tint from this face only. Preserve light and shade but
    // replace the old hue. Transparent background is never filled.
    for (let pass = 0; pass < 2; pass++) {
      const mean = coverage ? sum/coverage : 0;
      for (let y=top; y<endY; y++) {
        for (let x=left; x<endX; x++) {
          const i = 4*(y*base.width+x);
          if (!src[i+3] || mask?.[i/4]) continue;
          const z = g*(x+.5)+h*(y+.5)+k;
          if (!z) continue;
          const u = (a*(x+.5)+b*(y+.5)+c)/z;
          const v = (d*(x+.5)+e*(y+.5)+f)/z;
          if (u<0 || u>=1 || v<0 || v>=1) continue;
          const light = luminance(src, i);
          if (!pass) {
            sum += light*src[i+3];
            coverage += src[i+3];
            continue;
          }
          const tx = (u*repeatX % 1)*w - .5, ty = (v*repeatY % 1)*height - .5;
          const px = Math.floor(tx), py = Math.floor(ty);
          const fx = tx-px, fy = ty-py;
          const x0 = Math.max(0, px), x1 = Math.min(w-1, px+1);
          const y0 = Math.max(0, py), y1 = Math.min(height-1, py+1);
          const i00 = 4*(y0*w+x0), i01 = 4*(y0*w+x1), i10 = 4*(y1*w+x0), i11 = 4*(y1*w+x1);
          const w00 = (1-fx)*(1-fy)*pattern[i00+3]/255, w01 = fx*(1-fy)*pattern[i01+3]/255;
          const w10 = (1-fx)*fy*pattern[i10+3]/255, w11 = fx*fy*pattern[i11+3]/255;
          const opacity = w00+w01+w10+w11;
          if (opacity > 0) visible = true;
          const shade = 1 + strength*(light-mean)/(mean+35);
          for (let ch=0; ch<3; ch++) {
            const color = pattern[i00+ch]*w00 + pattern[i01+ch]*w01 +
                          pattern[i10+ch]*w10 + pattern[i11+ch]*w11;
            dst[i+ch] = dst[i+ch]*(1-opacity) + color*shade;
          }
        }
      }
    }
    return visible;
  }

  function project(base, swatch, faces, options) {
    const output = new ImageData(base.data.slice(), base.width, base.height);
    const empty = [];
    const mask = protectedPixels(base, options.protectedFaces);
    faces.forEach((points, index) => {
      if (!layFace(base, swatch, output, points, options.x, options.y, options.shading, mask)) empty.push(index+1);
    });
    return { output, empty };
  }

  if (typeof document === "undefined") {
    let base, swatch;
    self.onmessage = ({ data }) => {
      if (data.base) base = data.base;
      if (data.swatch) swatch = data.swatch;
      const { output, empty } = project(base, swatch, data.faces, data.options);
      self.postMessage({ id: data.id, output, empty }, [output.data.buffer]);
    };
  } else {
    window.tradeMaterialSurface = { validFace, project };
  }
})();
