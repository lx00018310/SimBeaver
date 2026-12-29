/* Parametric 2.5D component renderer. All dynamic state comes from the event timeline. */
(function () {
  const WIDTH = 1600, HEIGHT = 820;
  const BELT_Z = 9, RACK_HEIGHT = 5, LAYER_STAND_HEIGHT = 10;

  const COLORS = {
    floor: ['#f1f5f9', '#e2e8f0', '#cbd5e1'],
    dark: ['#334155', '#1e293b', '#0f172a'],
    steel: ['#94a3b8', '#64748b', '#475569'],
    orange: ['#f59e0b', '#d97706', '#b45309'],
    wood: ['#d6a868', '#b58648', '#8f6530'],
    asrs: ['#f59e0b', '#d97706', '#b45309'],
    lift: ['#38bdf8', '#0284c7', '#0369a1'],
    shelfBlue: ['#3b82f6', '#2563eb', '#1d4ed8'],
    shelfBeam: ['#f97316', '#ea580c', '#c2410c'],
    pallets: ['#64748b', '#475569', '#334155'],
    depal: ['#22c55e', '#16a34a', '#15803d'],
    diverter: ['#e2e8f0', '#94a3b8', '#64748b'],
    box: ['#eab308', '#ca8a04', '#a16207'],
    layer: ['#facc15', '#eab308', '#ca8a04'],
    finished: ['#10b981', '#059669', '#047857'],
    source: ['#f59e0b', '#d97706', '#b45309'],
    agvSupply: ['#f59e0b', '#d97706', '#b45309'],
    agvFin: ['#10b981', '#059669', '#047857'],
    agvEmpty: ['#06b6d4', '#0891b2', '#0e7490'],
    agvIdle: ['#94a3b8', '#64748b', '#475569'],
  };
  const CONV_COLORS = {
    yellow: ['#facc15', '#eab308', '#ca8a04'],
    cyan: ['#22d3ee', '#06b6d4', '#0891b2'],
  };

  function cartonCell(perLayer, slot, pw, pd) {
    const cols = Math.ceil(Math.sqrt(Math.max(1, perLayer)));
    const rows = Math.ceil(perLayer / cols);
    const r = Math.floor(slot / cols), c = slot % cols;
    const cw = pw / cols, cd = pd / rows;
    return { x: -pw / 2 + (c + 0.5) * cw, y: -pd / 2 + (r + 0.5) * cd, width: cw, depth: cd, next: (r + 1) * cols };
  }

  class GenericPlantRenderer {
    constructor(canvas, onSelect = null) {
      this.canvas = canvas;
      this.onSelect = onSelect;
      this.ratio = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = WIDTH * this.ratio;
      canvas.height = HEIGHT * this.ratio;
      this.ctx = canvas.getContext('2d');
      this.ctx.scale(this.ratio, this.ratio);

      this.bg = document.createElement('canvas');
      this.bg.width = canvas.width;
      this.bg.height = canvas.height;
      this.bgCtx = this.bg.getContext('2d');

      this.camera = { scale: 1.0, tx: 0, ty: 0 };
      this.bgKey = null;
      this.layout = null;
      this.fit = null;
      this.hitZones = [];
      this._bindInput();
    }

    _bindInput() {
      let dragging = false, moved = false, lx = 0, ly = 0;
      this.canvas.style.cursor = 'grab';
      this.canvas.addEventListener('wheel', e => {
        e.preventDefault();
        const rect = this.canvas.getBoundingClientRect();
        const cx = (e.clientX - rect.left) * WIDTH / rect.width;
        const cy = (e.clientY - rect.top) * HEIGHT / rect.height;
        this.zoomAt(cx, cy, e.deltaY < 0 ? 1.15 : 1 / 1.15);
      }, { passive: false });
      this.canvas.addEventListener('pointerdown', e => {
        if (e.button !== 0) return;
        dragging = true; moved = false; lx = e.clientX; ly = e.clientY;
        this.canvas.style.cursor = 'grabbing';
        this.canvas.setPointerCapture(e.pointerId);
      });
      this.canvas.addEventListener('pointermove', e => {
        if (!dragging) return;
        const rect = this.canvas.getBoundingClientRect();
        const dx = (e.clientX - lx) * WIDTH / rect.width;
        const dy = (e.clientY - ly) * HEIGHT / rect.height;
        if (Math.hypot(dx, dy) > 2) moved = true;
        lx = e.clientX; ly = e.clientY;
        this.camera.tx += dx; this.camera.ty += dy;
        this._clamp(); this.bgKey = null;
        if (this.onRepaint) this.onRepaint();
      });
      this.canvas.addEventListener('pointerup', e => {
        dragging = false; this.canvas.style.cursor = 'grab';
        if (!moved) {
          const rect = this.canvas.getBoundingClientRect();
          const cx = (e.clientX - rect.left) * WIDTH / rect.width;
          const cy = (e.clientY - rect.top) * HEIGHT / rect.height;
          this._hitTest(cx, cy);
        }
      });
      this.canvas.addEventListener('dblclick', () => {
        this.camera = { scale: 1.0, tx: 0, ty: 0 };
        this.bgKey = null;
        if (this.onRepaint) this.onRepaint();
      });
    }

    _hitTest(cx, cy) {
      let best = null, bestD = 36;
      for (const h of this.hitZones) {
        const d = Math.hypot(cx - h.px, cy - h.py);
        if (d < bestD) { bestD = d; best = h; }
      }
      if (best && this.onSelect) this.onSelect(best);
    }

    _clamp() {
      const s = Math.max(0.85, Math.min(4.2, this.camera.scale));
      this.camera.scale = s;
      this.camera.tx = Math.max(WIDTH * (1 - s) - 200, Math.min(200, this.camera.tx));
      this.camera.ty = Math.max(HEIGHT * (1 - s) - 200, Math.min(200, this.camera.ty));
    }

    zoomAt(cx, cy, factor) {
      const prev = this.camera.scale;
      const next = Math.max(0.85, Math.min(4.2, prev * factor));
      const r = next / prev;
      this.camera.tx = cx - (cx - this.camera.tx) * r;
      this.camera.ty = cy - (cy - this.camera.ty) * r;
      this.camera.scale = next;
      this._clamp(); this.bgKey = null;
      if (this.onRepaint) this.onRepaint();
    }

    _computeFit(layout) {
      const b = layout.bounds || { x_min: 0, x_max: 50000, y_min: 0, y_max: 25000 };
      const spanX = b.x_max - b.x_min, spanY = b.y_max - b.y_min;
      const mm = this.plan ? Math.max(spanX / 1390, spanY / 620, 1) : Math.max((spanX * .94 + spanY * .24) / 1390, (spanX * .058 + spanY * .96) / 620, 8);
      const wW = spanX / mm, wH = spanY / mm;
      // Compute projected bounding box of the 4 floor corners
      const rawProj = (wx, wy) => this.plan ? [wx, wy] : [wx * 0.94 - wy * 0.24, wx * 0.058 + wy * 0.96];
      const corners = [[0, 0], [wW, 0], [wW, wH], [0, wH]].map(([u, v]) => rawProj(u, v));
      const minPx = Math.min(...corners.map(c => c[0])), maxPx = Math.max(...corners.map(c => c[0]));
      const minPy = Math.min(...corners.map(c => c[1])), maxPy = Math.max(...corners.map(c => c[1]));
      const offX = (WIDTH - (maxPx - minPx)) / 2 - minPx;
      const offY = (HEIGHT - (maxPy - minPy)) / 2 - minPy + 18;
      const palW = Math.max(12, Math.min(22, 1150 / mm));
      return { x0: b.x_min, y0: b.y_max, mm, offX, offY, palW, palD: palW };
    }

    W([x, y]) {
      return [(x - this.fit.x0) / this.fit.mm, (this.fit.y0 - y) / this.fit.mm];
    }

    project(wx, wy, wz = 0) {
      const bx = this.fit.offX + (this.plan ? wx : wx * 0.94 - wy * 0.24);
      const by = this.fit.offY + (this.plan ? wy : wx * 0.058 + wy * 0.96 - wz);
      return [bx * this.camera.scale + this.camera.tx, by * this.camera.scale + this.camera.ty];
    }

    polygon(ctx, pts, fill, strokeColor, lw = 0.5) {
      ctx.beginPath();
      ctx.moveTo(pts[0][0], pts[0][1]);
      for (let i = 1; i < pts.length; i++) ctx.lineTo(pts[i][0], pts[i][1]);
      ctx.closePath();
      if (fill) { ctx.fillStyle = fill; ctx.fill(); }
      if (strokeColor) { ctx.strokeStyle = strokeColor; ctx.lineWidth = lw; ctx.stroke(); }
    }

    stroke(ctx, pts, color, w = 1, dashed = false) {
      ctx.beginPath();
      ctx.moveTo(pts[0][0], pts[0][1]);
      for (let i = 1; i < pts.length; i++) ctx.lineTo(pts[i][0], pts[i][1]);
      ctx.strokeStyle = color; ctx.lineWidth = w;
      ctx.setLineDash(dashed ? [6, 5] : []);
      ctx.stroke();
      ctx.setLineDash([]);
    }

    prism(ctx, x, y, z, w, d, h, pal, faces = [true, true, true]) {
      const a = this.project(x, y, z + h);
      const b = this.project(x + w, y, z + h);
      const c = this.project(x + w, y + d, z + h);
      const e = this.project(x, y + d, z + h);
      if (faces[2]) this.polygon(ctx, [b, c, this.project(x + w, y + d, z), this.project(x + w, y, z)], pal[2]);
      if (faces[1]) this.polygon(ctx, [e, c, this.project(x + w, y + d, z), this.project(x, y + d, z)], pal[1]);
      if (faces[0]) this.polygon(ctx, [a, b, c, e], pal[0]);
    }

    floorMark(ctx, x, y, w, d, fill, edge, lw = 0.7) {
      this.polygon(ctx, [
        this.project(x, y), this.project(x + w, y),
        this.project(x + w, y + d), this.project(x, y + d),
      ], fill, edge, lw);
    }

    moduleOutline(ctx, x, y, w, d, z, edge, lw = 0.9) {
      const a = this.project(x, y, z);
      this.stroke(ctx, [a, this.project(x + w, y, z), this.project(x + w, y + d, z), this.project(x, y + d, z), a], edge, lw);
    }

    drawLabel(ctx, wx, wy, z, text, color = '#0f172a', size = 10, align = 'center') {
      const [px, py] = this.project(wx, wy, z);
      ctx.save();
      ctx.font = `700 ${Math.max(8, Math.round(size * Math.min(1.3, this.camera.scale)))}px "Microsoft YaHei UI",sans-serif`;
      ctx.fillStyle = color; ctx.textAlign = align;
      ctx.fillText(text, px, py);
      ctx.restore();
    }

    drawBelt(ctx, fromMm, toMm, pal, edge, { widthMm = 650, z = BELT_Z, rollers = 7 } = {}) {
      const [ax, ay] = this.W(fromMm), [bx, by] = this.W(toMm);
      const width = widthMm / this.fit.mm;
      if (Math.abs(bx-ax) > .01 && Math.abs(by-ay) > .01) {
        const len=Math.hypot(bx-ax,by-ay), dx=(bx-ax)/len, dy=(by-ay)/len;
        const p=(f,n,h)=>this.project(ax+dx*f-dy*n,ay+dy*f+dx*n,h);
        const w=width/2;
        this.polygon(ctx,[p(0,-w,z),p(0,w,z),p(len,w,z),p(len,-w,z)],pal[0],edge,.8);
        for(let d=2;d<len;d+=rollers) this.stroke(ctx,[p(d,-w,z),p(d,w,z)],pal[2],.6);
        return;
      }
      const vert = Math.abs(bx - ax) < Math.abs(by - ay);
      const x = vert ? ax - width / 2 : Math.min(ax, bx);
      const y = vert ? Math.min(ay, by) : ay - width / 2;
      const w = vert ? width : Math.abs(bx - ax);
      const d = vert ? Math.abs(by - ay) : width;
      const len = vert ? d : w;
      if (len < 1) return;
      for (let u = 4; u < len - 2; u += 44) {
        for (const v of [0.8, Math.max(1, width - 2.6)]) {
          const [px, py] = vert ? [x + v, y + u] : [x + u, y + v];
          this.prism(ctx, px, py, 0, 1.8, 1.8, Math.max(1, z - 3), COLORS.dark);
        }
      }
      this.prism(ctx, x, y, Math.max(0, z - 3), w, d, 3, pal);
      for (let u = 3; u < len - 1; u += rollers) {
        const [p, q] = vert ? [[x + 1, y + u], [x + width - 1, y + u]] : [[x + u, y + 1], [x + u, y + width - 1]];
        this.stroke(ctx, [this.project(p[0], p[1], z + 0.1), this.project(q[0], q[1], z + 0.1)], pal[2], 0.65);
      }
      this.moduleOutline(ctx, x, y, w, d, z + 0.2, edge, 0.8);
    }

    drawStack(ctx, x, y, z, boxes, perLayer, pal, hasBoard, layerH = 2.6) {
      const w = this.fit.palW, d = this.fit.palD;
      if (hasBoard) {
        for (const beam of [1, w / 2 - 1, w - 3]) this.prism(ctx, x - w / 2 + beam, y - d / 2, z, 2, d, 1.4, COLORS.wood);
        this.prism(ctx, x - w / 2, y - d / 2, z + 1.4, w, d, 1.4, COLORS.wood);
      }
      const base = z + (hasBoard ? 2.8 : 0);
      const layers = Math.ceil(boxes / Math.max(1, perLayer));
      if (layers <= 0) return base;
      const slots = Math.min(perLayer, 12);
      const firstLv = Math.max(0, layers - 4);
      if (firstLv) this.prism(ctx, x - w / 2, y - d / 2, base, w, d, firstLv * layerH, pal);
      for (let lv = firstLv; lv < layers; lv++) {
        const count = Math.min(slots, Math.ceil((boxes - lv * perLayer) * slots / perLayer));
        for (let slot = 0; slot < count; slot++) {
          const cell = cartonCell(slots, slot, w, d);
          const top = lv >= layers - 2;
          const front = cell.next >= count || lv === layers - 1;
          const right = slot === cell.next - 1 || slot === count - 1;
          if (top || front || right) {
            this.prism(ctx, x + cell.x - cell.width / 2, y + cell.y - cell.depth / 2, base + lv * layerH,
                       cell.width - 0.2, cell.depth - 0.2, Math.max(0.1, layerH - 0.12), pal, [top, front, right]);
          }
        }
      }
      return base + layers * layerH;
    }

    // Cache dense block linework separately from the camera and animation.
    prepareInk(plot) {
      this.ink = null;
      if (!plot?.entities) return;
      const [left, bottom, right, top] = plot.bounds;
      const scale = 5120 / Math.max(right-left, top-bottom, 1);
      const canvas = document.createElement('canvas');
      canvas.width = Math.ceil((right-left)*scale)+2;
      canvas.height = Math.ceil((top-bottom)*scale)+2;
      const ctx = canvas.getContext('2d');
      ctx.setTransform(scale,0,0,scale,1-left*scale,1+top*scale);
      ctx.lineWidth = 1.35/scale;
      ctx.strokeStyle = '#35536a';
      for (const paths of plot.ink) {
        // Bound the size of each native Path2D, breaking only at entity boundaries.
        for (let i=0, end; i<paths.length; i=end) {
          end = paths.indexOf('M',i+400000);
          if (end<0) end=paths.length;
          ctx.stroke(new Path2D(paths.slice(i,end)));
        }
      }
      this.ink = {canvas,left,top,scale};
    }

    drawInk(ctx) {
      if (!this.ink) return;
      const {canvas,left,top,scale} = this.ink;
      const [x,y] = this.W([left,top]), [u,v] = this.project(x,y);
      const [a,b] = this.project(x+1,y), [c,d] = this.project(x,y+1);
      const k = scale*this.fit.mm;
      ctx.save();
      ctx.transform((a-u)/k,(b-v)/k,(c-u)/k,(d-v)/k,u,v);
      this.inkMatrix = ctx.getTransform();
      ctx.globalAlpha = this.plan ? 1 : .75;
      ctx.drawImage(canvas,-1,-1);
      ctx.restore();
    }

    drawBackground(layout) {
      const ctx = this.bgCtx;
      ctx.setTransform(this.ratio, 0, 0, this.ratio, 0, 0);
      const grad = ctx.createLinearGradient(0, 0, 0, HEIGHT);
      grad.addColorStop(0, '#ffffff'); grad.addColorStop(1, '#f8fafc');
      ctx.fillStyle = grad; ctx.fillRect(0, 0, WIDTH, HEIGHT);

      // 1. Building Floor + Grid + Columns
      const b = layout.bounds;
      const pad = layout.line_geometry ? 0 : 600;
      const [fx1, fy1] = this.W([b.x_min-pad, b.y_max+pad]);
      const [fx2, fy2] = this.W([b.x_max+pad, b.y_min-pad]);
      this.prism(ctx, fx1, fy1, -6, fx2 - fx1, fy2 - fy1, 6, COLORS.floor);
      for (let x = Math.ceil(fx1 / 36) * 36; x <= fx2; x += 36) {
        this.stroke(ctx, [this.project(x, fy1), this.project(x, fy2)], '#cbd5e188', 0.55);
      }
      for (let y = Math.ceil(fy1 / 36) * 36; y <= fy2; y += 36) {
        this.stroke(ctx, [this.project(fx1, y), this.project(fx2, y)], '#cbd5e188', 0.55);
      }
      this.moduleOutline(ctx, fx1, fy1, fx2 - fx1, fy2 - fy1, 0.5, '#64748b', 1.4);

      for (const col of (layout.columns || [])) {
        const [cx, cy] = this.W(col);
        this.prism(ctx, cx - 2.6, cy - 2.6, 0, 5.2, 5.2, 3.5, COLORS.dark);
      }

      this.drawInk(ctx);

      // 2. AGV Road Network (Orange lanes + Green directional arrows + Turn markers)
      const nodeMap = {};
      for (const n of (layout.road_network?.nodes || [])) nodeMap[n.id] = n;
      for (const e of (layout.road_network?.edges || [])) {
        const u = nodeMap[e.from], v = nodeMap[e.to];
        if (!u || !v) continue;
        const a = this.W([u.x, u.y]), bn = this.W([v.x, v.y]);
        if (u.x === v.x && u.y === v.y) continue;
        const estimated = this.plan && !this.covered.has(JSON.stringify([e.from,e.to]));
        this.stroke(ctx, [this.project(a[0], a[1], 0.3), this.project(bn[0], bn[1], 0.3)],
          '#ea580c99', 1.4 * Math.min(1.5, this.camera.scale), estimated);
        if (!e.bidirectional) {
          const len = Math.hypot(bn[0] - a[0], bn[1] - a[1]);
          if (len > 14) {
            const steps = Math.max(1, Math.min(4, Math.floor(len / 130)));
            const ux = (bn[0] - a[0]) / len, uy = (bn[1] - a[1]) / len, nx = -uy, ny = ux;
            for (let k = 1; k <= steps; k++) {
              const f = k / (steps + 1);
              const mx = a[0] + (bn[0] - a[0]) * f, my = a[1] + (bn[1] - a[1]) * f;
              this.polygon(ctx, [
                this.project(mx + ux * 8, my + uy * 8, 0.6),
                this.project(mx - ux * 3.5 + nx * 4, my - uy * 3.5 + ny * 4, 0.6),
                this.project(mx - ux * 3.5 - nx * 4, my - uy * 3.5 - ny * 4, 0.6),
              ], '#16a34acc');
            }
          }
        }
      }
      for (const pt of (layout.turn_markers || [])) {
        const [wx, wy] = this.W(pt);
        const [px, py] = this.project(wx, wy, 0.4);
        ctx.beginPath(); ctx.arc(px, py, 3 * Math.min(1.4, this.camera.scale), 0, Math.PI * 2);
        ctx.strokeStyle = '#ea580c77'; ctx.lineWidth = 0.9; ctx.stroke();
      }

      if (this.plan) {
        for (const c of layout.conveyors) {
          this.stroke(ctx,[c.start,c.end].map(p=>this.project(...this.W(p))),'#008698',2,
            !this.coverage?.covered_belts?.includes(c.id));
        }
        for (const station of layout.stations) {
          for (const point of station.racks || []) {
            const [u,v]=this.project(...this.W(point));
            ctx.strokeStyle='#7032a8';
            ctx.strokeRect(u-3,v-3,6,6);
          }
          const [x,y] = this.project(...this.W([station.x,station.y]));
          ctx.fillStyle=this.coverage?.bound_ids?.includes(station.id)?'#7032a8':'#ae540f';
          ctx.beginPath(); ctx.arc(x,y,4,0,Math.PI*2); ctx.fill();
          ctx.font='bold 13px "Microsoft YaHei UI",sans-serif';
          ctx.fillText(station.id,x+7,y-6);
        }
        return;
      }

      // 3. Zones (AS/RS, Shelf Rack, Dispatch/WIP Buffer Grids)
      for (const z of (layout.zones || [])) {
        const [x1, y1] = this.W([z.x_min, z.y_max]);
        const [x2, y2] = this.W([z.x_max, z.y_min]);
        const k = z.kind || '';
        const fillMap = { asrs: '#fff7eddd', shelf: '#eff6ffdd', dispatch_buffer: '#ecfdf5dd', wip_buffer: '#f5f3ffdd', loading_docks: '#e0f2fedd' };
        const edge = z.color || '#64748b';
        this.floorMark(ctx, x1, y1, x2 - x1, y2 - y1, fillMap[k] || '#f8fafcdd', edge, 1.1);
        this.drawLabel(ctx, x1 + 6, y1 + 11, 1.0, z.name || z.id, edge, 9.5, 'left');

        if (k === 'shelf' && z.bays) {
          const sz = (z.slot_size || 1550) / this.fit.mm, h = sz / 2;
          for (const [bx, by, lvls] of z.bays) {
            const [wx, wy] = this.W([bx, by]);
            this.floorMark(ctx, wx - h, wy - h, sz, sz, '#dbeafe', '#3b82f6', 0.55);
            for (const ox of [-h + 0.5, h - 1.9]) for (const oy of [-h + 0.5, h - 1.9]) {
              this.prism(ctx, wx + ox, wy + oy, 0, 1.4, 1.4, lvls * 8.5 + 2, COLORS.shelfBlue);
            }
            for (let lv = 1; lv <= lvls; lv++) {
              const rz = lv * 8.5 - 1.4;
              this.prism(ctx, wx - h + 0.7, wy + h - 1.6, rz, sz - 1.4, 1.1, 1.1, COLORS.shelfBeam);
              this.prism(ctx, wx - h + 0.7, wy - h + 0.5, rz, sz - 1.4, 1.1, 1.1, COLORS.shelfBeam);
            }
          }
        } else if (k === 'loading_docks' && z.slots) {
          const sz = (z.slot_size || 1800) / this.fit.mm, h = sz / 2;
          const laneLen = 3600 / this.fit.mm;
          z.slots.forEach((pt, idx) => {
            const [wx, wy] = this.W(pt);
            this.floorMark(ctx, wx - h, wy - laneLen * 0.75, sz, laneLen, '#bae6fd99', '#0284c7', 0.8);
            this.prism(ctx, wx - h * 0.78, wy - laneLen * 0.72, 0, sz * 0.78, laneLen * 0.55, 4.5, ['#38bdf8', '#0284c7', '#0369a1']);
            if (!this.layout?.line_geometry?.loading_docks || !this.shippingView) this.drawLabel(ctx, wx, wy - laneLen * 0.82, 5.2, 'L' + (idx + 1), '#0369a1', 8.5, 'center');
          });
        } else if (z.slots) {
          const sz = (z.slot_size || 1400) / this.fit.mm, h = sz / 2;
          const slotFill = k === 'wip_buffer' ? '#ede9fe99' : '#d1fae599';
          for (const pt of z.slots) {
            const [wx, wy] = this.W(pt);
            this.floorMark(ctx, wx - h, wy - h, sz, sz, slotFill, edge + '99', 0.65);
            this.stroke(ctx, [this.project(wx - h + 1, wy - h + 1), this.project(wx + h - 1, wy + h - 1)], edge + '66', 0.5);
            this.stroke(ctx, [this.project(wx + h - 1, wy - h + 1), this.project(wx - h + 1, wy + h - 1)], edge + '66', 0.5);
          }
        } else if (k === 'asrs' && z.sub_elements) {
          const se = z.sub_elements;
          const drawBox = (rect, pal, hz, ed) => {
            if (!rect) return;
            const [a, b0] = this.W([rect[0][0], rect[1][1]]), [c, d0] = this.W([rect[1][0], rect[0][1]]);
            this.prism(ctx, a, b0, 0, Math.max(2, c - a), Math.max(2, d0 - b0), hz, pal);
            this.moduleOutline(ctx, a, b0, Math.max(2, c - a), Math.max(2, d0 - b0), hz + 0.1, ed, 0.8);
          };
          drawBox(se.spine, COLORS.asrs, 5, '#d97706');
          drawBox(se.finished_conveyor, COLORS.asrs, 5, '#059669');
          drawBox(se.lift_shaft, COLORS.lift, 26, '#0284c7');
          drawBox(se.return_conveyor, COLORS.asrs, 5, '#ea580c');
          drawBox(se.supply_upper, COLORS.asrs, 5, '#d97706');
          drawBox(se.supply_vert, COLORS.asrs, 5, '#d97706');
          drawBox(se.supply_conveyor, COLORS.asrs, 5, '#d97706');
          drawBox(se.stacker_box, ['#8b5cf6', '#7c3aed', '#6d28d9'], 13, '#7c3aed');
          for (const [dk, col] of [[se.finished_dock, '#059669'], [se.return_dock, '#ea580c'], [se.supply_dock, '#d97706']]) {
            if (!dk) continue;
            const [dx, dy] = this.W(dk);
            this.floorMark(ctx, dx - 12, dy - 12, 24, 24, '#e0f2fe', col, 1.1);
            this.stroke(ctx, [this.project(dx - 9, dy - 9), this.project(dx + 9, dy + 9)], col, 0.6);
            this.stroke(ctx, [this.project(dx + 9, dy - 9), this.project(dx - 9, dy + 9)], col, 0.6);
          }
        }
      }

      // 4. Depalletizer Bases (Infeed belt, empty magazine, B-slot, singulator roller table)
      for (const s of (layout.stations || [])) {
        if (s.kind !== 'depalletizer') continue;
        const [cx, cy] = this.W(s.stand || [s.x, s.y]);
        const dir = s.dir || 1;
        if (s.infeed_belt) {
          this.drawBelt(ctx, s.infeed_belt[0], s.infeed_belt[1], COLORS.pallets, '#0891b2', { widthMm: 1600, z: 4.5, rollers: 8 });
        }
        if (s.empty_belt) {
          this.drawBelt(ctx, s.empty_belt[0], s.empty_belt[1], COLORS.pallets, '#0d9488', { widthMm: 1500, z: 4.5, rollers: 5 });
        }
        if (s.empty_slot) {
          const [ex, ey] = this.W(s.empty_slot);
          for (const dx of [-13, 10]) this.prism(ctx, ex + dx, ey - 10, 4.5, 2.6, 20, 11, COLORS.orange);
        }
        for (const [idx, pt] of (s.infeed_slots || []).entries()) {
          const [sx, sy] = this.W(pt);
          this.floorMark(ctx, sx - 8, sy - 8, 16, 16, idx === 0 ? '#fef3c7' : '#e2e8f0', '#d97706', 0.6);
        }
        if (s.b_slot) {
          const [bx, by] = this.W(s.b_slot);
          this.floorMark(ctx, bx - 10, by - 10, 20, 20, '#dcfce7', '#16a34a', 0.8);
          this.prism(ctx, bx - 9, by - 9, 0, 18, 18, 2.8, COLORS.pallets);
          this.stroke(ctx, [this.project(bx - 8, by - 8, 3), this.project(bx + 8, by + 8, 3)], '#16a34a', 0.8);
          this.stroke(ctx, [this.project(bx + 8, by - 8, 3), this.project(bx - 8, by + 8, 3)], '#16a34a', 0.8);
        }
        // Singulator roller table
        for (const dx of [-11, 8]) for (const dy of [-10, 7]) this.prism(ctx, cx + dx, cy + dy, 0, 2.6, 2.6, 7.5, COLORS.steel);
        this.prism(ctx, cx - 12, cy - 11, LAYER_STAND_HEIGHT - 3, 24, 22, 3, COLORS.depal);
        this.moduleOutline(ctx, cx - 12, cy - 11, 24, 22, LAYER_STAND_HEIGHT, '#15803d', 0.8);
        for (let i = -10; i <= 10; i += 4) {
          this.stroke(ctx, [this.project(cx + i, cy - 10, LAYER_STAND_HEIGHT), this.project(cx + i, cy + 10, LAYER_STAND_HEIGHT)], '#14532d', 0.7);
        }
        if (s.out_pt) {
          const [ox, oy] = this.W(s.out_pt);
          const start = cx + dir * 12;
          this.prism(ctx, Math.min(start, ox), oy - 6, BELT_Z - 3, Math.max(4, Math.abs(ox - start)), 12, 3, COLORS.depal);
        }
      }

      // 5. Main Conveyors + Diverters + Flow Arrows
      for (const c of (layout.conveyors || [])) {
        if (c.kind === 'branch') continue;
        const pal = CONV_COLORS[c.color_tag] || CONV_COLORS.yellow;
        this.drawBelt(ctx, c.start, c.end, pal, pal[2], { widthMm: c.width || 650, z: c.z_level || BELT_Z });
        for (const dv of (c.diverters || [])) {
          const [dx, dy] = this.W(dv);
          this.prism(ctx, dx - 4.4, dy - 4.4, (c.z_level || BELT_Z) + 0.2, 8.8, 8.8, 1, COLORS.diverter);
        }
      }

      // 6. Palletizer Steel-Grate Assembly Racks
      for (const s of (layout.stations || [])) {
        if (s.kind !== 'palletizer') continue;
        const sz = (s.rack_size || 1550) / this.fit.mm, h = sz / 2;
        for (const rpt of (s.racks || [])) {
          const [rx, ry] = this.W(rpt);
          this.floorMark(ctx, rx - h, ry - h, sz, sz, '#f3e8ff', '#9333ea', 0.85);
          for (const px of [rx - h + 0.7, rx + h - 3.1]) for (const py of [ry - h + 0.7, ry + h - 3.1]) {
            this.prism(ctx, px, py, 0, 2.4, 2.4, RACK_HEIGHT, COLORS.dark);
          }
          this.prism(ctx, rx - h + 0.7, ry - h + 0.7, RACK_HEIGHT - 1.4, sz - 1.4, sz - 1.4, 1.4, COLORS.steel);
          for (let k = 1; k < 3; k++) {
            this.stroke(ctx, [this.project(rx - h + 0.7 + k * (sz - 1.4) / 3, ry - h + 0.7, RACK_HEIGHT + 0.1),
                              this.project(rx - h + 0.7 + k * (sz - 1.4) / 3, ry + h - 0.7, RACK_HEIGHT + 0.1)], '#eab308', 0.65);
            this.stroke(ctx, [this.project(rx - h + 0.7, ry - h + 0.7 + k * (sz - 1.4) / 3, RACK_HEIGHT + 0.1),
                              this.project(rx + h - 0.7, ry - h + 0.7 + k * (sz - 1.4) / 3, RACK_HEIGHT + 0.1)], '#eab308', 0.65);
          }
        }
      }

      // 7. Branch Conveyors (drawn after main lines so crossover z_level overlays cleanly)
      for (const c of (layout.conveyors || [])) {
        if (c.kind !== 'branch') continue;
        const pal = CONV_COLORS[c.color_tag] || CONV_COLORS.cyan;
        this.drawBelt(ctx, c.start, c.end, pal, pal[2], { widthMm: c.width || 600, z: c.z_level || BELT_Z });
      }
    }

    drawDepalArm(ctx, s, phase, carrying, slot) {
      const [cx, cy] = this.W(s.stand || [s.x, s.y]);
      const dir = s.dir || 1;
      const [bx, by] = this.W([s.x, s.y]);
      const [sx, sy] = slot && s.b_slot ? this.W(s.b_slot) : s.infeed_slots?.[0] ? this.W(s.infeed_slots[0]) : [cx - dir * 18, cy + 16];
      const u = 0.5 - 0.5 * Math.cos(phase * Math.PI * 2);
      const x = sx + (cx - sx) * u, y = sy + (cy - sy) * u, z = 13 + Math.sin(u * Math.PI) * 13;
      const sc = this.camera.scale;

      this.prism(ctx, bx - 8, by - 7, 0, 16, 14, 4, COLORS.dark);
      this.prism(ctx, bx - 6.5, by - 5.5, 4, 13, 11, 5, COLORS.steel);
      this.prism(ctx, bx - 5, by - 5, 9, 10, 10, 7, COLORS.orange);

      const dx = x - bx, dy = y - by, dz = z + 8 - 16;
      const reach = Math.max(1, Math.hypot(dx, dy));
      const dist = Math.max(1, Math.hypot(reach, dz));
      const h = Math.sqrt(Math.max(0, 38 * 38 - (dist / 2) * (dist / 2)));
      const up = h * 0.866, lat = h * 0.5 * dir;
      const sh = this.project(bx, by, 16);
      const el = this.project(bx + dx / 2 + (dy * lat - dx * dz * up / dist) / reach,
                              by + dy / 2 - (dx * lat + dy * dz * up / dist) / reach,
                              16 + dz / 2 + reach * up / dist);
      const wr = this.project(x, y, z + 8);

      ctx.save(); ctx.lineCap = 'round';
      const link = (a, b, w) => {
        this.stroke(ctx, [a, b], '#78350f', (w + 1.4) * sc);
        this.stroke(ctx, [a, b], '#ea580c', w * sc);
        this.stroke(ctx, [[a[0], a[1] - sc], [b[0], b[1] - sc]], '#fb923c', (w - 2) * sc);
      };
      const joint = (pt, r) => {
        for (const [k, col] of [[1, '#1e293b'], [0.75, '#f59e0b'], [0.45, '#475569']]) {
          ctx.beginPath(); ctx.arc(pt[0], pt[1], r * k * sc, 0, Math.PI * 2); ctx.fillStyle = col; ctx.fill();
        }
      };
      link(sh, el, 8.5); joint(sh, 6); link(el, wr, 6.5); joint(el, 5.2);
      ctx.restore();

      for (const off of [-4, 4]) {
        for (const px of [-6, 0, 6]) this.prism(ctx, x + px - 1.4, y + off - 1.4, z, 2.8, 2.8, 1.6, COLORS.dark);
        this.prism(ctx, x - 7.5, y + off - 0.8, z + 1.6, 15, 1.6, 1.6, COLORS.steel);
      }
      this.prism(ctx, x - 1.8, y - 5.5, z + 3.2, 3.6, 11, 1.4, carrying ? COLORS.agvEmpty : COLORS.orange);
      joint(wr, 3.8);
      if (carrying) this.drawStack(ctx, x, y, Math.max(4, z - 3.6), 10, 10, COLORS.layer, false, 3.2);
    }

    drawRobotArm(ctx, x, y, work) {
      this.floorMark(ctx, x - 9, y - 8, 18, 16, '#e2e8f0', '#7c3aed', 0.8);
      this.prism(ctx, x - 6.5, y - 5.5, 0, 13, 11, 4, COLORS.dark);
      this.prism(ctx, x - 4, y - 3, 4, 8, 6, 4.5, COLORS.steel);
      const [u, v, z] = work ? [work.x, work.y, work.z + 3.8] : [x + 8, y + 6, 17];
      const reach = u < x ? -1 : 1;
      const nodes = [[x, y, 8.5], [x, y, 17], [x - 4.5 * reach, y, Math.max(30, z + 9)], [u, v, z + 3.5]].map(p => this.project(p[0], p[1], p[2]));
      ctx.save(); ctx.lineCap = ctx.lineJoin = 'round';
      const sw = 4.2 * this.camera.scale;
      this.stroke(ctx, nodes, '#451a03', sw * 1.25);
      this.stroke(ctx, nodes, work ? '#f59e0b' : '#d97706', sw);
      for (const pt of nodes.slice(1)) {
        ctx.beginPath(); ctx.arc(pt[0], pt[1], sw * 0.55, 0, Math.PI * 2);
        ctx.fillStyle = '#334155'; ctx.fill();
        ctx.strokeStyle = '#fbbf24'; ctx.lineWidth = sw * 0.18; ctx.stroke();
      }
      ctx.restore();
      this.prism(ctx, u - 2.2, v - 1.8, z, 4.4, 3.6, 1.4, COLORS.steel);
    }

    drawAgv(ctx, x, y, agv) {
      const pal = !agv.busy ? COLORS.agvIdle : agv.mission === 'finished' ? COLORS.agvFin : COLORS.agvSupply;
      const horiz = Math.abs(agv.dx || 1) >= Math.abs(agv.dy || 0);
      const w = horiz ? 21 : 16, d = horiz ? 16 : 21;
      this.floorMark(ctx, x - w / 2 - 1.2, y - d / 2 - 1.2, w + 2.4, d + 2.4, 'rgba(15,23,42,0.16)');
      this.prism(ctx, x - w / 2, y - d / 2, 1.4, w, d, 4.2, pal);
      this.prism(ctx, x - w / 2 + 2.2, y - d / 2 + 2.2, 5.6, w - 4.4, d - 4.4, 1.1, COLORS.dark);
      const [px, py] = this.project(x, y, 7.2);
      ctx.save();
      ctx.font = `700 ${Math.max(8, Math.round(9 * Math.min(1.4, this.camera.scale)))}px system-ui,sans-serif`;
      ctx.textAlign = 'center'; ctx.fillStyle = '#ffffff';
      ctx.fillText(String((agv.index ?? 0) + 1), px, py + 3);
      ctx.restore();
      if (agv.carrying_board) {
        this.drawStack(ctx, x, y, 6.8, agv.cargo || 0, 10, agv.mission === 'finished' ? COLORS.finished : COLORS.source, true, 2.1);
      }
    }

    render(layout, frame, tick, plot, check) {
      if (!layout || !frame) return;
      if (this.layout !== layout) {
        this.shippingView = !!frame.trucks;
        this.prepareInk(plot);
        this.coverage = check;
        this.covered = new Set((check?.covered_edges || []).map(pair=>JSON.stringify(pair)));
        this.layout = layout;
        this.fit = this._computeFit(layout);
        this.camera = { scale: 1.0, tx: 0, ty: 0 };
        this.bgKey = null;
      }
      const key = `${layout.drawing}:${this.camera.scale}:${this.camera.tx}:${this.camera.ty}`;
      if (key !== this.bgKey) {
        this.drawBackground(layout);
        this.bgKey = key;
      }

      const ctx = this.ctx;
      ctx.clearRect(0, 0, WIDTH, HEIGHT);
      ctx.drawImage(this.bg, 0, 0, WIDTH, HEIGHT);
      this.hitZones = [];

      if (frame.trucks) {
        const slots = layout.line_geometry.loading_docks.slots;
        frame.trucks.forEach((truck,i)=>{
          const [x,y]=this.W(slots[i]);
          if (truck && !this.plan) {
            const width=layout.line_geometry.loading_docks.slot_size/this.fit.mm;
            this.prism(ctx,x-width*.45,y-width*.7,5,width*.9,width*1.4,6,COLORS.steel);
            this.prism(ctx,x-width*.45,y+width*.7,5,width*.9,width*.4,7,COLORS.dark);
            if(truck.ratio>0)this.prism(ctx,x-width*.4,y-width*.65,11,width*.8,width*1.3*truck.ratio,2,COLORS.finished);
          }
          this.drawLabel(ctx,x,y, this.plan?0:15,'L'+(i+1)+(truck?' · '+Math.floor(truck.ratio*100)+'%':' 空闲'),'#064c6f',10,'center');
        });
      }
      if (this.plan) {
        for (const cell of frame.cells || []) {
          const [x,y] = this.project(...this.W(cell.point));
          ctx.fillStyle = '#005846';
          ctx.fillRect(x-3,y-3,6,6);
          ctx.font='bold 13px "Microsoft YaHei UI",sans-serif';
          ctx.fillText(cell.ops.map(op=>op.name).join(' / '),x+7,y-6);
        }
        for (const item of [...(frame.cartons || []), ...(frame.agvs || [])]) {
          const [x,y] = this.project(...this.W([item.x,item.y]));
          const vehicle = item.index != null;
          ctx.fillStyle = vehicle ? '#005eb5' : '#ba4707';
          ctx.beginPath(); ctx.arc(x,y,vehicle ? 6 : 2.5,0,Math.PI*2); ctx.fill();
          if (vehicle) {
            ctx.font='bold 12px sans-serif';
            ctx.fillText(item.id,x+8,y+11);
          }
        }
        return;
      }

      // 1. Zone dynamic occupancy (shelf pallets & buffer grid pallets)
      for (const z of (layout.zones || [])) {
        let occ = frame.zones?.[z.id] ?? 0;
        if (z.kind === 'shelf' && z.bays) {
          for (const [bx, by, lvls] of z.bays) {
            const [wx, wy] = this.W([bx, by]);
            for (let lv = 0; lv < lvls && occ > 0; lv++) {
              this.drawStack(ctx, wx, wy, lv * 8.5 + 0.2, 0, 10, COLORS.wood, true, 1.4);
              occ--;
            }
          }
        } else if (z.slots) {
          const pal = (z.kind === 'wip_buffer' || z.kind === 'loading_docks') ? COLORS.finished : COLORS.source;
          for (let i = 0; i < z.slots.length; i++) {
            const boxes = Array.isArray(occ) ? occ[i] : i < occ ? 48 : 0;
            if (!boxes) continue;
            const [wx, wy] = this.W(z.slots[i]);
            this.drawStack(ctx, wx, wy, 0.2, boxes, 10, pal, true, 2.0);
          }
        }
      }

      // 2. Depalletizer infeed pallets, B-slot, empty stack, singulator layer
      for (const s of (layout.stations || [])) {
        if (s.kind !== 'depalletizer') continue;
        const st = frame.depalletizers?.[s.id] || {};
        for (let i = 0; i < Math.min((s.infeed_slots || []).length, st.infeed_pallets || 0); i++) {
          const [sx, sy] = this.W(s.infeed_slots[i]);
          this.drawStack(ctx, sx, sy, 4.6, st.pallets?.[i] ?? st.a_boxes, 10, COLORS.source, true, 2.0);
        }
        if (st.b_loaded && s.b_slot) {
          const [bx, by] = this.W(s.b_slot);
          this.drawStack(ctx, bx, by, 3.0, st.b_boxes, 10, COLORS.source, true, 2.0);
        }
        if (s.empty_slot) {
          const [ex, ey] = this.W(s.empty_slot);
          for (let k = 0; k < Math.min(6, st.empty_stack || 0); k++) {
            this.drawStack(ctx, ex, ey, 4.6 + k * 2.9, 0, 10, COLORS.wood, true, 1.4);
          }
        }
        const [lx, ly] = this.W(s.stand || [s.x, s.y]);
        this.drawStack(ctx, lx, ly, LAYER_STAND_HEIGHT, st.layer_boxes || 0, st.layer_initial || 10, COLORS.layer, false, 3.2);
      }

      // 3. Depth-sorted AGVs + Assembly Rack Pallet Stacks
      const drawables = [];
      const pulse = 0.5 + 0.5 * Math.sin(tick * 5);
      for (const s of (layout.stations || [])) {
        if (s.kind !== 'palletizer') continue;
        const st = frame.stations?.[s.id] || {};
        const sz = (s.rack_size || 1550) / this.fit.mm, h = sz / 2;
        for (const [ri, rpt] of (s.racks || []).entries()) {
          const [rx, ry] = this.W(rpt);
          if (st.waiting_racks?.[ri]) {
            this.moduleOutline(ctx, rx - h - 2, ry - h - 2, sz + 4, sz + 4, RACK_HEIGHT + 2.5, `rgba(16,185,129,${0.5 + 0.5 * pulse})`, 2.0);
          }
          drawables.push({ kind: 'rack', x: rx, y: ry, boxes: st.rack_boxes?.[ri] ?? 0 });
        }
      }
      for (const agv of (frame.agvs || [])) {
        const [ax, ay] = this.W([agv.x, agv.y]);
        drawables.push({ kind: 'agv', x: ax, y: ay, agv });
      }
      drawables.sort((a, b) => this.project(a.x, a.y)[1] - this.project(b.x, b.y)[1]);
      for (const item of drawables) {
        if (item.kind === 'agv') {
          this.drawAgv(ctx, item.x, item.y, item.agv);
          const [px, py] = this.project(item.x, item.y, 12);
          this.hitZones.push({ px, py, title: item.agv.id, kv: [
            ['任务', item.agv.trip_label || item.agv.mission],
            ['状态', item.agv.state],
            ['载箱', `${item.agv.cargo || 0} 箱`],
          ]});
        } else {
          this.drawStack(ctx, item.x, item.y, RACK_HEIGHT, item.boxes, 10, COLORS.finished, true, 2.4);
        }
      }

      // 4. Moving 3D Cartons on Conveyors
      for (const c of (frame.cartons || [])) {
        const [cx, cy] = this.W([c.x, c.y]);
        const w=Math.max(4.8,Math.min(32,320/this.fit.mm)), x=cx;
        this.prism(ctx, x-w/2, cy-w*.45, c.z || (BELT_Z+.2), w,w*.9,w*.8,COLORS.box);
      }

      // 5. Articulated Robot Arms + Depalletizer 2-link IK Arms
      for (const s of (layout.stations || [])) {
        if (s.kind === 'palletizer') {
          const [rx, ry] = this.W([s.x, s.y]);
          const st = frame.stations?.[s.id] || {done:0};
          const rpt = s.racks?.[st.active_slot || 0] || [s.x, s.y];
          const [sx, sy] = this.W(st.pickPoint || [s.x, s.y]);
          const [tx, ty] = this.W(rpt);
          const u = 0.5 - 0.5 * Math.cos((st.arm_phase || 0) * Math.PI * 2);
          const wx = sx + (tx - sx) * u, wy = sy + (ty - sy) * u, wz = 10 + Math.sin(u * Math.PI) * 13;
          const work = st.busy ? { x: wx, y: wy, z: wz } : null;
          if (work) this.prism(ctx, work.x - 2.4, work.y - 2.2, work.z, 4.8, 4.4, 3.8, COLORS.box);
          this.drawRobotArm(ctx, rx, ry, work);
          const [px, py] = this.project(rx, ry, 22);
          this.hitZones.push({ px, py, title: s.name || s.id, kv: [
            ['累计码垛', `${st.done} 箱`],
            ['当前SKU', st.sku || '待命'],
            ['组装位箱数', (st.rack_boxes || []).join(' / ')],
          ]});
        } else if (s.kind === 'depalletizer') {
          const st = frame.depalletizers?.[s.id] || {};
          this.drawDepalArm(ctx, s, st.arm_phase || 0, !!st.carrying, st.slot);
          const [lx, ly] = this.W([s.x, s.y]);
          const [px, py] = this.project(lx, ly, 24);
          this.hitZones.push({ px, py, title: s.name || s.id, kv: [
            ['供托队列', `${st.a_boxes||0} 箱`],
            ['另侧托位', `${st.b_boxes||0} 箱`],
            ['抓手', st.carrying ? '吸附搬运' : '回程'],
          ]});
        }
      }

      // 6. Vision Camera Portals + Active Laser Scan Fans
      for (const vp of (layout.vision_portals || [])) {
        const [wx, wy] = this.W([vp.x, vp.y]);
        const active = !!frame.vision_active?.[vp.id];
        const bz = vp.z_base || BELT_Z;
        this.prism(ctx, wx - 6, wy - 1, bz, 1.4, 2, 10, COLORS.dark);
        this.prism(ctx, wx + 4.6, wy - 1, bz, 1.4, 2, 10, COLORS.dark);
        this.prism(ctx, wx - 6, wy - 1.3, bz + 9, 12, 2.6, 1.8, active ? ['#22d3ee', '#06b6d4', '#0891b2'] : COLORS.steel);
        const [lx, ly] = this.project(wx, wy, bz + 11.4);
        ctx.beginPath(); ctx.arc(lx, ly, active ? 3.0 : 1.8, 0, Math.PI * 2);
        ctx.fillStyle = active ? '#06b6d4' : '#64748b'; ctx.fill();
        if (active) {
          this.polygon(ctx, [
            this.project(wx, wy, bz + 9),
            this.project(wx - 4, wy, bz + 1),
            this.project(wx + 4, wy, bz + 1),
          ], 'rgba(6, 182, 212, 0.28)', '#06b6d4', 0.6);
        }
      }

      for (const cell of frame.cells||[]) {
        const [x,y]=this.W(cell.point), w=Math.max(9,440/this.fit.mm);
        const tint=cell.paused?'#d97706':cell.active.length?'#028c7a':'#64748b';
        for(const side of [-1,1]){
          this.prism(ctx,x+side*w-2,y-4,0,4,8,w+BELT_Z,COLORS.dark);
        }
        this.prism(ctx,x-w-2,y-4,w+BELT_Z,2*w+4,8,4,COLORS.steel);
        const label=cell.ops.map(o=>o.name+' '+o.seconds+'s × '+o.parallel).join(' / ');
        this.drawLabel(ctx,x+w+12,y,w+BELT_Z,label,tint,16,'left');
        const [px,py]=this.project(x,y,w+BELT_Z);
        cell.active.forEach(({phase},i)=>{
          ctx.fillStyle='#ccece5';ctx.fillRect(px+w+14,py+8+i*6,88,4);
          ctx.fillStyle=tint;ctx.fillRect(px+w+14,py+8+i*6,88*phase,4);
        });
        this.hitZones.push({px,py,title:label,kv:[['加工中',cell.active.length+' 箱'],['状态',cell.paused?'计划停机':cell.active.length?'运行':'空闲']]});
      }

      // Dock labels use the actual transfer coordinates.
      for (const s of layout.stations || []) {
        if (['depalletizer','palletizer'].includes(s.kind)) continue;
        const [x,y]=this.W([s.x,s.y]);
        this.floorMark(ctx,x-8,y-8,16,16,'#ccece5','#0f766e');
        this.drawLabel(ctx,x+10,y+2,2,s.name || s.id,'#075c55',10,'left');
      }

      // 7. Crisp White Pill Badges for Stations & AGVs
      ctx.save();
      ctx.font = `600 ${Math.max(9, Math.round(9.5 * Math.min(1.25, this.camera.scale)))}px "Microsoft YaHei UI",sans-serif`;
      ctx.textAlign = 'center';
      const drawPill = (wx, wy, z, text, border) => {
        const [px, py] = this.project(wx, wy, z);
        if (px < -30 || px > WIDTH + 30 || py < -15 || py > HEIGHT + 15) return;
        const tw = ctx.measureText(text).width + 10;
        ctx.fillStyle = 'rgba(255,255,255,0.92)';
        ctx.fillRect(px - tw / 2, py - 10, tw, 15);
        ctx.strokeStyle = border; ctx.lineWidth = 0.9;
        ctx.strokeRect(px - tw / 2, py - 10, tw, 15);
        ctx.fillStyle = '#0f172a';
        ctx.fillText(text, px, py + 1);
      };
      for (const s of (layout.stations || [])) {
        if (s.kind === 'palletizer') {
          const [rx, ry] = this.W([s.x, s.y]);
          const st = frame.stations?.[s.id];
          drawPill(rx, ry - 15, 31, `${s.id} · ${(st?.rack_boxes || []).join('/')}`, '#9333ea');
        } else if (s.kind === 'depalletizer') {
          const [lx, ly] = this.W([s.x, s.y]);
          drawPill(lx, ly + 18, 28, s.name || s.id, '#16a34a');
        }
      }
      for (const agv of (frame.agvs || [])) {
        const [ax, ay] = this.W([agv.x, agv.y]);
        drawPill(ax, ay, 22, `${agv.id}·${agv.trip_label || agv.state}`, agv.fleet==='direct'?'#0369a1':agv.fleet==='loading'||agv.mission==='finished'?'#059669':'#d97706');
      }
      ctx.restore();
    }
  }

  window.GenericPlantRenderer = GenericPlantRenderer;
})();

function replayStations(routes, pals, depals) {
  const byIndex = (key, index, stations) => {
    const ids = [...stations.keys()].sort((a,b) => a.localeCompare(b, 'en', {numeric:true}));
    for (const route of routes) {
      if (Number.isInteger(route[index])) ids[route[index]] = route[key];
    }
    return ids;
  };
  return {robots:byIndex('pal','robot_index',pals), sides:byIndex('depal','side_index',depals)};
}
