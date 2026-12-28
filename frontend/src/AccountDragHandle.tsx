import { useEffect, useRef, useState, type PointerEvent } from 'react'
import { createPortal } from 'react-dom'
import type { Account } from './api'

interface AccountDragHandleProps {
  account: Account
  onMove: (targetId: number) => void
}

interface DragPreview {
  x: number
  y: number
  line: { left: number; top: number; width: number } | null
}

function rowsFor(handle: HTMLElement) {
  const source = handle.closest<HTMLElement>('[data-account-row]')!
  const rows = Array.from(source.parentElement!.querySelectorAll<HTMLElement>(':scope > [data-account-row]'))
  return { rows, from: rows.indexOf(source) }
}

export default function AccountDragHandle({ account, onMove }: AccountDragHandleProps) {
  const [preview, setPreview] = useState<DragPreview | null>(null)
  const cancelDrag = useRef<(() => void) | null>(null)
  useEffect(() => () => cancelDrag.current?.(), [])

  function startDrag(event: PointerEvent<HTMLButtonElement>) {
    event.stopPropagation()
    if (event.button !== 0 || !event.isPrimary || cancelDrag.current) return
    event.preventDefault()
    const { currentTarget: handle, pointerId, clientY: startY } = event
    const { rows, from } = rowsFor(handle)
    const toolbar = document.querySelector('[data-account-toolbar]')
    const bottomBar = document.querySelector('.panel-batch-bar')
    let x = event.clientX
    let y = startY
    let moving = false
    let frame = 0

    // Use the destination row's slot, even when cards have different heights.
    function destination() {
      const index = rows.findIndex((row) => y < row.getBoundingClientRect().bottom)
      return index === -1 ? rows.length - 1 : index
    }

    function draw() {
      frame = 0
      const top = Math.max(0, toolbar?.getBoundingClientRect().bottom ?? 0)
      const edge = window.innerHeight - (bottomBar?.getBoundingClientRect().height ?? 0)
      const speed = Math.min(0, y - top - 40) || Math.max(0, y - edge + 40)
      if (speed) {
        const previous = window.scrollY
        window.scrollBy(0, Math.max(-16, Math.min(16, speed / 3)))
        if (window.scrollY !== previous) frame = requestAnimationFrame(draw)
      }
      const to = destination()
      const { left, width, top: rowTop, bottom } = rows[to].getBoundingClientRect()
      setPreview({
        x: Math.max(8, Math.min(x + 16, window.innerWidth - 184)),
        y: Math.max(8, Math.min(y - 40, window.innerHeight - 44)),
        line: to === from ? null : { left, width, top: (to < from ? rowTop : bottom) - 1 },
      })
    }

    function move(e: globalThis.PointerEvent) {
      if (e.pointerId !== pointerId) return
      x = e.clientX
      y = e.clientY
      if (!moving && Math.abs(y - startY) < 4) return
      moving = true
      if (!frame) frame = requestAnimationFrame(draw)
    }

    function cancel() {
      cancelAnimationFrame(frame)
      handle.removeEventListener('pointermove', move)
      handle.removeEventListener('pointerup', finish)
      handle.removeEventListener('pointercancel', cancel)
      handle.removeEventListener('lostpointercapture', cancel)
      window.removeEventListener('keydown', cancelOnKey, true)
      window.removeEventListener('blur', cancel)
      if (handle.hasPointerCapture(pointerId)) handle.releasePointerCapture(pointerId)
      cancelDrag.current = null
      setPreview(null)
    }

    function cancelOnKey(e: KeyboardEvent) {
      if (e.key !== 'Escape' && e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return
      e.stopPropagation()
      e.preventDefault()
      if (e.key === 'Escape') cancel()
    }

    function finish(e: globalThis.PointerEvent) {
      if (e.pointerId !== pointerId) return
      y = e.clientY
      cancel()
      if (!moving || !handle.isConnected) return
      // A refresh or a reorder in another tab may have changed the drop targets.
      const current = rowsFor(handle).rows
      if (current.length !== rows.length || rows.some((row, index) => row !== current[index])) return
      onMove(Number(rows[destination()].dataset.accountRow))
    }

    handle.setPointerCapture(pointerId)
    cancelDrag.current = cancel
    handle.addEventListener('pointermove', move)
    handle.addEventListener('pointerup', finish)
    handle.addEventListener('pointercancel', cancel)
    handle.addEventListener('lostpointercapture', cancel)
    window.addEventListener('keydown', cancelOnKey, true)
    window.addEventListener('blur', cancel)
  }

  return (
    <>
      <button
        type="button"
        data-account-handle={account.id}
        aria-label={`调整「${account.name}」的位置`}
        aria-keyshortcuts="ArrowUp ArrowDown"
        title="上下拖动排序，也可用 ↑ ↓ 移动"
        className="-mx-1 grid h-10 w-10 shrink-0 cursor-grab touch-none select-none place-items-center rounded-small text-default-400 outline-none hover:bg-default-100 hover:text-foreground focus-visible:ring-2 focus-visible:ring-focus active:cursor-grabbing active:text-primary lg:h-8 lg:w-6"
        onPointerDown={startDrag}
        onMouseDown={(event) => event.stopPropagation()}
        onClick={(event) => event.stopPropagation()}
      >
        <svg viewBox="0 0 16 20" width="16" height="20" fill="currentColor" aria-hidden="true">
          <circle cx="5" cy="4" r="1.5" /><circle cx="11" cy="4" r="1.5" />
          <circle cx="5" cy="10" r="1.5" /><circle cx="11" cy="10" r="1.5" />
          <circle cx="5" cy="16" r="1.5" /><circle cx="11" cy="16" r="1.5" />
        </svg>
      </button>
      {preview && createPortal(
        <div aria-hidden="true" className="pointer-events-none fixed inset-0 z-40">
          {preview.line && <div className="absolute h-0.5 rounded-full bg-primary" style={preview.line} />}
          <div
            className="absolute max-w-44 truncate rounded-medium border border-primary/40 bg-content1 px-3 py-1.5 text-sm font-medium text-foreground shadow-medium"
            style={{ left: preview.x, top: preview.y }}
          >
            {account.name}
          </div>
        </div>,
        document.body,
      )}
    </>
  )
}
