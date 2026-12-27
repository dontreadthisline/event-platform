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
