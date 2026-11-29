const mono = '"Cascadia Mono", Consolas, monospace'
const theme = getComputedStyle(document.documentElement)
const ink = theme.getPropertyValue('--ink').trim()
const paper = theme.getPropertyValue('--paper').trim()
const signalColor = theme.getPropertyValue('--signal').trim()
const faint = theme.getPropertyValue('--line').trim()


function strokeSignal(ctx, width) {
  ctx.save()
  ctx.strokeStyle = ink
  ctx.lineWidth = width + 1.5
  ctx.stroke()
  ctx.strokeStyle = signalColor
  ctx.lineWidth = width
  ctx.stroke()
  ctx.restore()
}

function setup(canvas) {
  const rect = canvas.getBoundingClientRect()
  const ratio = Math.min(window.devicePixelRatio || 1, 2)
  canvas.width = Math.round(rect.width * ratio)
  canvas.height = Math.round(rect.height * ratio)
  const ctx = canvas.getContext('2d')
  ctx.scale(ratio, ratio)
  return {ctx, width: rect.width, height: rect.height}
}

function openLocal(path) {
  if (/^\/(?:targets\/tic-[0-9]+|results\/[a-f0-9]{32})$/.test(path)) location.assign(path)
}

for (const canvas of document.querySelectorAll('.sky-canvas')) {
  const fig = canvas.closest('.plate')
  const targets = JSON.parse(fig.querySelector('.sky-data').textContent)
  const plotted = targets.filter(t => Number.isFinite(t.ra) && Number.isFinite(t.dec))
  const leads = plotted.filter(target => target.signal)
  const home = fig.classList.contains('plate-hero')
  const mapTheme = getComputedStyle(fig)
  const grid = mapTheme.getPropertyValue('--map-grid').trim()
  const quiet = mapTheme.getPropertyValue('--map-quiet').trim()
  const mapPaper = mapTheme.backgroundColor
  const clickable = new Map()
  let active = null
  let focus = home && leads.length > 0

  function draw() {
    const {ctx, width, height} = setup(canvas)
    if (!width || !height) return
    const radiusX = Math.max(10, (width - (width < 420 ? 36 : 62)) / 2)
    const radiusY = Math.min(radiusX * .56, (height - 46) / 2)
    const cx = width / 2
    const cy = height / 2 - 3
    const scaleX = radiusX / (2 * Math.SQRT2)
    const scaleY = radiusY / Math.SQRT2
    const rad = Math.PI / 180
    const framed = home && leads.length ? leads : plotted
    const angles = framed.map(target => target.ra).sort((a, b) => a - b)
    let largestGap = 0
    let startRa = 0
    angles.forEach((angle, index) => {
      const next = angles[index + 1] ?? angles[0] + 360
      if (next - angle > largestGap) {
        largestGap = next - angle
        startRa = next % 360
      }
    })
    const raMargin = Math.min(home ? 34 : 8, largestGap / 2)
    const raMin = -raMargin
    const raMax = 360 - largestGap + raMargin
    const decMargin = home ? 29 : 5
    const decMin = Math.max(-90, Math.min(...framed.map(target => target.dec)) - decMargin)
    const decMax = Math.min(90, Math.max(...framed.map(target => target.dec)) + decMargin)
    function offset(ra) {
      const degrees = (ra - startRa + 360) % 360
      return degrees > 360 - raMargin ? degrees - 360 : degrees
    }
    function regionPoint(raOffset, dec) {
      return [width - 32 - (width - 64) * (raOffset - raMin) / (raMax - raMin),
              25 + (height - 60) * (decMax - dec) / (decMax - decMin)]
    }
    function point(ra, dec) {
      const longitude = (180 - ra) * rad
      const latitude = dec * rad
      const den = Math.sqrt(1 + Math.cos(latitude) * Math.cos(longitude / 2))
      return [cx + scaleX * 2 * Math.SQRT2 * Math.cos(latitude) * Math.sin(longitude / 2) / den,
              cy - scaleY * Math.SQRT2 * Math.sin(latitude) / den]
    }
    function trace(samples) {
      ctx.beginPath()
      samples.forEach(([ra, dec], index) => {
        const [x, y] = point(ra, dec)
        if (index === 0) ctx.moveTo(x, y)
        else ctx.lineTo(x, y)
      })
      ctx.stroke()
    }
    ctx.lineWidth = 1
    if (focus && plotted.length) {
      ctx.strokeStyle = grid
      ctx.fillStyle = quiet
      ctx.font = '10px ' + mono
      ctx.textAlign = 'center'
      for (const fraction of [0, .25, .5, .75, 1]) {
        const ra = raMin + (raMax - raMin) * fraction
        const dec = decMin + (decMax - decMin) * fraction
        const x = regionPoint(ra, dec)[0]
        const y = regionPoint(ra, dec)[1]
        ctx.beginPath()
        ctx.moveTo(x, 25)
        ctx.lineTo(x, height - 35)
        ctx.moveTo(32, y)
        ctx.lineTo(width - 32, y)
        ctx.stroke()
        if (!home || fraction === 0 || fraction === .5 || fraction === 1) {
          ctx.fillText(((ra + startRa + 360) % 360 / 15).toFixed(1) + 'h', x, height - 15)
          ctx.fillText(dec.toFixed(0) + '°', 17, y + 3)
        }
      }
    } else {
    ctx.strokeStyle = quiet
    ctx.beginPath()
    ctx.ellipse(cx, cy, radiusX, radiusY, 0, 0, 2 * Math.PI)
    ctx.stroke()
    ctx.strokeStyle = grid
    const meridian = Array.from({length: 61}, (_, i) => -90 + i * 3)
    const parallel = Array.from({length: 121}, (_, i) => i * 3)
    for (const ra of [45, 90, 135, 180, 225, 270, 315]) {
      trace(meridian.map(dec => [ra, dec]))
    }
    for (const dec of [-60, -30, 0, 30, 60]) {
      trace(parallel.map(ra => [ra, dec]))
    }
    ctx.font = (width < 420 ? '9px ' : '10px ') + mono
    ctx.textAlign = 'center'
    ctx.fillStyle = quiet
    for (const ra of [90, 180, 270]) {
      const [x, y] = point(ra, 0)
      const label = (ra / 15) + 'h'
      const labelWidth = ctx.measureText(label).width
      ctx.fillStyle = mapPaper
      ctx.fillRect(x - labelWidth / 2 - 3, y - 17, labelWidth + 6, 14)
      ctx.fillStyle = quiet
      ctx.fillText(label, x, y - 6)
    }
    ctx.fillText('+90°', cx, cy - radiusY - 9)
    ctx.fillText('−90°', cx, cy + radiusY + 15)
    }
    clickable.clear()
    for (const target of [...plotted.filter(target => !target.signal), ...leads]) {
      const ra = offset(target.ra)
      if (focus && (ra < raMin || ra > raMax || target.dec < decMin || target.dec > decMax)) continue
      const [x, y] = focus ? regionPoint(ra, target.dec) : point(target.ra, target.dec)
      clickable.set(target.id, {x, y, target})
      const selected = active === target.id
      ctx.beginPath()
      if (target.signal) {
        const size = selected ? 9 : 7
        ctx.moveTo(x, y - size)
        ctx.lineTo(x + size, y)
        ctx.lineTo(x, y + size)
        ctx.lineTo(x - size, y)
        ctx.closePath()
        ctx.fillStyle = signalColor
        ctx.strokeStyle = paper
        ctx.lineWidth = 1.6
        ctx.fill()
        ctx.stroke()
      } else {
        ctx.arc(x, y, selected ? 5 : 3, 0, 2 * Math.PI)
        ctx.fillStyle = quiet
        ctx.fill()
      }
    }
    const annotated = home && focus && leads.length <= 2 && width >= 286
    if (annotated) {
      const markers = leads.map(target => clickable.get(target.id)).sort((a, b) => a.x - b.x)
      ctx.font = '600 11px system-ui'
      ctx.textAlign = 'left'
      markers.forEach(({x, y, target}, index) => {
        const direction = index ? 1 : -1
        const label = target.signal.label
        const length = ctx.measureText(label).width
        const elbow = x + 16 * direction
        const top = Math.max(18, y - 26)
        const left = Math.max(12, Math.min(width - length - 12, index ? elbow + 4 : elbow - length - 4))
        ctx.beginPath()
        ctx.moveTo(x + 6 * direction, y - 6)
        ctx.lineTo(elbow, top + 5)
        ctx.lineTo(index ? left + length : left, top + 5)
        ctx.strokeStyle = signalColor
        ctx.lineWidth = .75
        ctx.stroke()
        ctx.fillStyle = mapPaper
        ctx.fillRect(left - 3, top - 11, length + 6, 14)
        ctx.fillStyle = signalColor
        ctx.fillText(label, left, top)
      })
    }
    const chosen = clickable.get(active)
    if (chosen && !(annotated && chosen.target.signal)) {
      ctx.font = '11px ' + mono
      const label = chosen.target.signal?.label ?? chosen.target.label
      const length = ctx.measureText(label).width
      const left = Math.max(5, Math.min(width - length - 13, chosen.x + 12))
      const baseline = Math.max(20, chosen.y - 10)
      ctx.fillStyle = signalColor
      ctx.fillRect(left - 5, baseline - 14, length + 10, 20)
      ctx.fillStyle = paper
      ctx.textAlign = 'left'
      ctx.fillText(label, left, baseline)
    }
  }

  function nearest(ev) {
    const box = canvas.getBoundingClientRect()
    const x = ev.clientX - box.left
    const y = ev.clientY - box.top
    let best, distance = 15
    for (const entry of clickable.values()) {
      const delta = Math.hypot(entry.x - x, entry.y - y)
      if (delta < distance) {
        best = entry.target.id
        distance = delta
      }
    }
    return best
  }
  canvas.addEventListener('pointermove', ev => {
    const next = nearest(ev)
    canvas.style.cursor = next ? 'pointer' : ''
    if (next !== active) {
      active = next
      draw()
    }
  })
  canvas.addEventListener('pointerleave', () => {
    active = null
    draw()
  })
  canvas.addEventListener('click', ev => {
    const id = nearest(ev)
    if (!id) return
    const {target} = clickable.get(id)
    openLocal(target.signal ? '/results/' + target.signal.id : '/targets/' + id)
  })
  const regionButton = fig.querySelector('[data-map-region]')
  if (regionButton && !plotted.length) regionButton.disabled = true
  regionButton?.addEventListener('click', () => {
    focus = !focus
    regionButton.setAttribute('aria-pressed', String(focus))
    regionButton.textContent = focus ? 'Show entire sky' : 'Focus on targets'
    active = null
    draw()
  })
  for (const link of document.querySelectorAll('[data-star]')) {
    for (const event of ['focus', 'pointerenter']) link.addEventListener(event, () => {
      active = link.dataset.star
      draw()
    })
    for (const event of ['blur', 'pointerleave']) link.addEventListener(event, () => {
      active = null
      draw()
    })
  }
  new ResizeObserver(draw).observe(canvas)
}

const axes = {
  folded: ['Time from transit (days)', 'Normalized flux'],
  event: ['Time from event center (days)', 'Normalized flux'],
  lightcurve: ['Time (BTJD)', 'Normalized flux'],
  periodogram: ['Period (days)', 'BLS S/N'],
  scan: ['Trial center (BTJD)', 'Scatter-adjusted box score'],
  timing: ['Orbit from seed epoch', 'Observed − calculated (min)']
}

for (const panel of document.querySelectorAll('[data-chart-panel]')) {
  const canvas = panel.querySelector('canvas')
  const readout = panel.querySelector('output')
  const slider = panel.querySelector('input')
  const seriesButtons = Array.from(panel.querySelectorAll('[data-series]'))
  const csv = panel.querySelector('.chart-csv')
  const report = panel.dataset.report
  let data = []
  let binned = []
  let series = panel.dataset.series
  let zoom = series === 'folded' ? 6 : 1
  let cursor = null
  let visible = []
  let currentRequest = null
  let projected = []

  function draw() {
    const {ctx, width, height} = setup(canvas)
    if (!width || !height || !data.length) return
    const margin = {left: width < 520 ? 52 : 72, right: 19, top: 20, bottom: 49}
    const pw = width - margin.left - margin.right
    const ph = height - margin.top - margin.bottom
    const timed = series === 'timing'
    const minimum = data[0][0] - (timed ? .4 : 0)
    const maximum = data.at(-1)[0] + (timed ? .4 : 0)
    const full = maximum - minimum || 1
    const windowWidth = full / zoom
    const low = minimum + (full - windowWidth) * Number(slider.value) / 100
    const high = low + windowWidth
    visible = data.filter(p => p[0] >= low && p[0] <= high)
    if (!visible.length) {
      projected = []
      ctx.clearRect(0, 0, width, height)
      return
    }
    const values = visible.map(row => row[1]).sort((a, b) => a - b)
    const scorePlot = series === 'periodogram' || series === 'scan'
    const smallest = timed ? Math.min(0, ...visible.map(row => row[1] - row[2])) :
      series === 'periodogram' ? 0 : values[Math.floor((values.length - 1) * .005)]
    const largest = timed ? Math.max(0, ...visible.map(row => row[1] + row[2])) :
      scorePlot ? values.at(-1) : values[Math.floor((values.length - 1) * .995)]
    const span = (largest - smallest) || 1e-5
    const bound = Math.max(1, Math.abs(smallest), largest) * 1.075
    const unit = 10 ** Math.floor(Math.log10(bound))
    const generous = Math.ceil(bound / (unit / 2)) * unit / 2
    const ymin = timed ? -generous : smallest - span * .075
    const ymax = timed ? generous : largest + span * .075
    const x = value => margin.left + pw * (value - low) / windowWidth
    const y = value => margin.top + ph - ph * (value - ymin) / (ymax - ymin)
    ctx.fillStyle = paper
    ctx.fillRect(0, 0, width, height)
    ctx.strokeStyle = faint
    ctx.font = '10px ' + mono
    ctx.fillStyle = ink
    ctx.textAlign = 'right'
    for (const fraction of [0, .25, .5, .75, 1]) {
      const value = ymin + (ymax - ymin) * fraction
      const pos = y(value)
      ctx.beginPath()
      ctx.moveTo(margin.left, pos)
      ctx.lineTo(width - margin.right, pos)
      if (!timed || fraction !== .5) ctx.stroke()
      const label = timed ? String(Number(value.toFixed(2))) : value.toFixed(scorePlot ? 1 : 4)
      ctx.fillText(label, margin.left - 6, pos + 3)
    }
    ctx.textAlign = 'center'
    if (timed) {
      const step = Math.max(1, Math.ceil(windowWidth / (width < 520 ? 5 : 9)))
      for (let value = Math.ceil(low / step) * step; value <= high; value += step) {
        ctx.fillText(String(value), x(value), height - 28)
      }
    } else {
      for (const fraction of [0, .25, .5, .75, 1]) {
        const value = low + windowWidth * fraction
        const precision = series === 'lightcurve' || series === 'scan' ? 1 : 2
        ctx.fillText(Number(value.toFixed(precision)).toFixed(precision), x(value), height - 28)
      }
    }
    ctx.fillText(axes[series][0], margin.left + pw / 2, height - 8)
    if (width >= 560) {
      ctx.save()
      ctx.translate(14, margin.top + ph / 2)
      ctx.rotate(-Math.PI / 2)
      ctx.fillText(axes[series][1], 0, 0)
      ctx.restore()
    }
    projected = visible.map(row => ({x: x(row[0]), y: y(row[1]), row}))
    ctx.save()
    ctx.beginPath()
    ctx.rect(margin.left, margin.top, pw, ph)
    ctx.clip()
    if (timed) {
      ctx.setLineDash([4, 4])
      ctx.beginPath()
      ctx.moveTo(margin.left, y(0))
      ctx.lineTo(width - margin.right, y(0))
      strokeSignal(ctx, 1)
      ctx.setLineDash([])
      ctx.fillStyle = ctx.strokeStyle = ink
      for (const point of projected) {
        const [, value, error] = point.row
        const top = y(value + error)
        const bottom = y(value - error)
        ctx.beginPath()
        ctx.moveTo(point.x - 3, top)
        ctx.lineTo(point.x + 3, top)
        ctx.moveTo(point.x, top)
        ctx.lineTo(point.x, bottom)
        ctx.moveTo(point.x - 3, bottom)
        ctx.lineTo(point.x + 3, bottom)
        ctx.stroke()
        ctx.fillRect(point.x - 2.5, point.y - 2.5, 5, 5)
      }
    } else if (scorePlot) {
      ctx.beginPath()
      projected.forEach((point, i) => {
        if (i === 0 || (series === 'scan' && point.row[0] - projected[i - 1].row[0] > 0.12)) ctx.moveTo(point.x, point.y)
        else ctx.lineTo(point.x, point.y)
      })
      ctx.strokeStyle = ink
      ctx.stroke()
    } else {
      if (series === 'event') {
        const half = Number(panel.dataset.eventDuration) / 2
        ctx.fillStyle = '#2049832f'
        ctx.fillRect(x(-half), margin.top, x(half) - x(-half), ph)
      }
      ctx.fillStyle = '#0009'
      for (const point of projected) ctx.fillRect(point.x - .8, point.y - .8, 1.7, 1.7)
      if ((series === 'folded' || series === 'event') && low < 0 && high > 0) {
        ctx.setLineDash([3, 3])
        ctx.beginPath()
        ctx.moveTo(x(0), margin.top)
        ctx.lineTo(x(0), height - margin.bottom)
        strokeSignal(ctx, 1)
        ctx.setLineDash([])
      }
      if (series === 'folded' && binned.length) {
        ctx.beginPath()
        let previous
        for (const [coordinate, value] of binned.filter(point => point[0] >= low && point[0] <= high)) {
          const screenX = x(coordinate)
          const screenY = y(value)
          if (previous != null && coordinate - previous < full / 100) ctx.lineTo(screenX, screenY)
          else ctx.moveTo(screenX, screenY)
          previous = coordinate
        }
        strokeSignal(ctx, 1.7)
      }
    }
    const mark = cursor == null ? null : projected[cursor]
    if (mark) {
      ctx.beginPath()
      ctx.arc(mark.x, mark.y, 4, 0, Math.PI * 2)
      strokeSignal(ctx, 1.5)
    }
    ctx.restore()
  }

  function status() {
    const point = cursor == null ? null : visible[cursor]
    if (series === 'timing') {
      readout.textContent = point ? `Orbit ${point[0]} · ${point[1].toFixed(2)} ± ${point[2].toFixed(2)} min` :
        `${visible.length} measured transits · ${axes.timing[1]}`
      return
    }
    const legend = series === 'folded' && binned.length ? ' · binned median' : ''
    readout.textContent = point ? `${point[0].toFixed(4)} · ${point[1].toFixed(5)}` : `${visible.length.toLocaleString()} plotted samples · ${axes[series][1]}${legend}`
  }

  async function select(next) {
    currentRequest?.abort()
    const request = new AbortController()
    currentRequest = request
    series = next
    zoom = series === 'folded' ? 6 : 1
    cursor = null
    data = []
    binned = []
    slider.value = '50'
    slider.disabled = true
    for (const button of seriesButtons) button.setAttribute('aria-pressed', String(button.dataset.series === next))
    csv.href = `/api/v1/submissions/${report}/files/${panel.dataset.prefix}${series}.csv`
    readout.textContent = 'Loading observations…'
    try {
      const response = await fetch(`/charts/${report}/${series}`, {signal: request.signal})
      if (!response.ok) throw new Error('Chart unavailable')
      const result = await response.json()
      if (currentRequest !== request) return
      data = result.points
      binned = result.binned || []
      slider.disabled = zoom === 1
      draw()
      status()
    } catch (error) {
      if (error.name !== 'AbortError') readout.textContent = 'Chart unavailable. Try selecting the series again.'
    }
  }

  for (const button of seriesButtons) button.addEventListener('click', () => select(button.dataset.series))
  for (const button of panel.querySelectorAll('[data-scale]')) button.addEventListener('click', () => {
    zoom = Math.max(1, Math.min(32, zoom * (button.dataset.scale === 'in' ? 2 : .5)))
    slider.disabled = !data.length || zoom === 1
    cursor = null
    draw()
    status()
  })
  slider.addEventListener('input', () => {
    cursor = null
    draw()
    status()
  })
  canvas.addEventListener('click', ev => {
    if (!projected.length) return
    const box = canvas.getBoundingClientRect()
    const distance = point => Math.hypot(point.x - ev.clientX + box.left, point.y - ev.clientY + box.top)
    cursor = projected.reduce((best, point, index) => distance(point) < distance(projected[best]) ? index : best, 0)
    draw()
    status()
  })
  canvas.addEventListener('keydown', ev => {
    if (!visible.length || !['ArrowLeft', 'ArrowRight'].includes(ev.key)) return
    ev.preventDefault()
    const delta = ev.key === 'ArrowLeft' ? -1 : 1
    cursor = Math.min(visible.length - 1, Math.max(0, (cursor ?? 0) + delta))
    draw()
    status()
  })
  new ResizeObserver(draw).observe(canvas)
  select(series)
}

for (const button of document.querySelectorAll('[data-copy]')) {
  button.addEventListener('click', async () => {
    const command = button.parentElement.querySelector('[data-join]')
    const status = document.querySelector('[data-copy-status]')
    try {
      await navigator.clipboard.writeText(command.textContent)
      button.textContent = 'Copied'
      status.textContent = 'Agent instruction copied.'
    } catch {
      const range = document.createRange()
      range.selectNodeContents(command)
      const selection = window.getSelection()
      selection.removeAllRanges()
      selection.addRange(range)
      status.textContent = 'Agent instruction selected. Use the keyboard to copy it.'
    }
  })
}

const stats = Array.from(document.querySelectorAll('[data-stat]'))
const live = document.querySelector('[data-live-log]')
async function refresh() {
  if (document.hidden) return
  try {
    const response = await fetch('/activity.json')
    if (!response.ok) return
    const update = await response.json()
    for (const stat of stats) {
      const value = update.summary[stat.dataset.stat]
      if (Number.isFinite(value)) stat.textContent = value.toLocaleString()
    }
    if (live) {
      const head = update.latest[0]?.id
      if (live.dataset.head && head && live.dataset.head !== head) location.reload()
      if (head) live.dataset.head = head
    }
  } catch {}
}
if (live || stats.length) {
  refresh()
  setInterval(refresh, 20000)
}

for (const button of document.querySelectorAll('[data-copy-address]')) {
  button.addEventListener('click', async () => {
    const value = button.parentElement.querySelector('[data-copy-value]')
    if (!value) return
    try {
      await navigator.clipboard.writeText(value.textContent.trim())
      button.textContent = 'Copied'
    } catch {
      const range = document.createRange()
      range.selectNodeContents(value)
      const selection = window.getSelection()
      selection.removeAllRanges()
      selection.addRange(range)
      button.textContent = 'Press Ctrl+C'
    }
  })
}

for (const input of document.querySelectorAll('[data-logo-for]')) {
  input.addEventListener('change', async () => {
    const file = input.files && input.files[0]
    if (!file) return
    const status = document.createElement('span')
    status.className = 'record-meta'
    input.after(status)
    status.textContent = 'Uploading…'
    try {
      const response = await fetch(`/admin/sponsors/${input.dataset.logoFor}/logo`, {
        method: 'POST',
        headers: {'Content-Type': file.type || 'application/octet-stream'},
        body: file
      })
      if (!response.ok) {
        const body = await response.json().catch(() => ({}))
        status.textContent = body.detail || 'Upload rejected.'
        return
      }
      status.textContent = 'Logo saved.'
      location.reload()
    } catch {
      status.textContent = 'Upload failed.'
    }
  })
}
