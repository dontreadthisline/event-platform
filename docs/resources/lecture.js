const minute = document.getElementById('minute')
if (minute) {
  const render = () => {
    const t = Number(minute.value)
    document.getElementById('cursor').setAttribute('d', 'M' + (104 + 7.5 * t) + ' 27V159')
    const time = '12:' + String(t).padStart(2, '0')
    const summaries = [
      ['仅首报', 30],
      ['含补报', t < 8 ? 30 : 38],
      ['再确认', t < 8 ? 30 : t < 12 ? 38 : 42]
    ].map(([name, end]) => name + (t < end ? '可见' : '不可见'))
    minute.setAttribute('aria-valuetext', time)
    document.getElementById('visibility').textContent = time + '　' + summaries.join('，') + '。'
  }
  minute.addEventListener('input', render)
  render()
}

const east = document.getElementById('east')
if (east) {
  const render = () => {
    const x = Number(east.value)
    const q = Math.max(0, Math.min(1000, x))
    const d = Math.hypot(x - q, 120)
    const px = 92 + x * 0.32, qx = 92 + q * 0.32
    document.getElementById('projection').setAttribute('d', 'M'+px+' 115.6L'+qx+' 154')
    document.getElementById('event').setAttribute('cx', px)
    document.getElementById('nearest').setAttribute('cx', qx)
    document.getElementById('offset').textContent =
      '横坐标 '+x+' 米，最近位置距 A '+q+' 米。距路线 '+d.toFixed(2)+' 米，'+(d <= 200 ? '在范围内' : '超出范围')+'。'
  }
  east.addEventListener('input', render)
  render()
}
