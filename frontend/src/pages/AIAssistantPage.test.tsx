import { act, cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import { api, ApiError, setAccessToken } from '../services/api'
import { AIAssistantPage } from './AIAssistantPage'

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); setAccessToken(undefined) })

function renderAssistant() {
  vi.spyOn(api, 'get').mockResolvedValue({ data: [] } as never)
  return render(<MemoryRouter><AIAssistantPage /></MemoryRouter>)
}

describe('AI assistant', () => {
  it('sends on Enter and preserves a newline on Shift+Enter', async () => {
    const post = vi.spyOn(api, 'post').mockResolvedValueOnce({ data: { conversation_id: 'conversation-enter', message: 'Received.' } } as never)
    renderAssistant()
    const user = userEvent.setup()
    const textarea = screen.getByLabelText('Message the assistant')

    await user.type(textarea, 'First line')
    await user.keyboard('{Shift>}{Enter}{/Shift}')
    expect(textarea).toHaveValue('First line\n')
    await user.type(textarea, 'Second line')
    await user.keyboard('{Enter}')

    expect(await screen.findByText('Received.')).toBeInTheDocument()
    expect(post).toHaveBeenCalledOnce()
    expect(post).toHaveBeenCalledWith('/ai/chat', { message: 'First line\nSecond line', conversation_id: undefined })
    expect(textarea).toHaveValue('')
  })

  it('sends a chat message, displays clarification, prepares a preview, and confirms the saved result', async () => {
    const post = vi.spyOn(api, 'post')
      .mockResolvedValueOnce({ data: { conversation_id: 'conversation-1', message: 'Which group should I use?', missing_fields: ['group'] } } as never)
      .mockResolvedValueOnce({ data: { conversation_id: 'conversation-1', message: 'Ready to add dinner.', pending_action_id: 'action-1', action_preview: { action: 'Create expense', group: 'Goa Trip', description: 'Dinner', amount: '1200.00', currency: 'INR', payer: 'Alice', split_type: 'Equal', expense_date: '2026-11-10', participants: [{ name: 'Alice', amount: '600.00' }, { name: 'Rahul', amount: '600.00' }] } } } as never)
      .mockResolvedValueOnce({ data: { result: { description: 'Dinner', total_amount: '1200.00', currency: 'INR' } } } as never)
    renderAssistant()
    const user = userEvent.setup()
    const textarea = screen.getByLabelText('Message the assistant')
    await user.type(textarea, 'Add dinner for 1200')
    await user.click(screen.getByRole('button', { name: 'Send' }))
    expect(await screen.findByText('Which group should I use?')).toBeInTheDocument()
    expect(screen.getByText('Needed: group')).toBeInTheDocument()
    await user.clear(textarea)
    await user.type(textarea, 'Goa Trip')
    await user.click(screen.getByRole('button', { name: 'Send' }))
    expect(await screen.findByText('Ready to add dinner.')).toBeInTheDocument()
    expect(screen.getByText('INR 1200.00')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /Confirm action/ }))
    expect(await screen.findByText(/Dinner — INR 1200.00 was recorded successfully/)).toBeInTheDocument()
    expect(post).toHaveBeenLastCalledWith('/ai/actions/action-1/confirm')
  })

  it('cancels a pending action and displays server errors', async () => {
    const post = vi.spyOn(api, 'post')
      .mockResolvedValueOnce({ data: { conversation_id: 'conversation-1', message: 'Review this expense.', pending_action_id: 'action-2', action_preview: { action: 'Create expense', group: 'Trip', description: 'Lunch', amount: '500.00', currency: 'INR', payer: 'Alice', split_type: 'Equal', expense_date: '2026-11-10', participants: [] } } } as never)
      .mockResolvedValueOnce({ data: { status: 'cancelled' } } as never)
    renderAssistant()
    const user = userEvent.setup()
    await user.type(screen.getByLabelText('Message the assistant'), 'Add lunch')
    await user.click(screen.getByRole('button', { name: 'Send' }))
    await screen.findByText('Review this expense.')
    await user.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(await screen.findByText('The pending action was cancelled.')).toBeInTheDocument()
    expect(post).toHaveBeenLastCalledWith('/ai/actions/action-2/cancel')

    post.mockRejectedValueOnce(new ApiError('Ollama is unavailable.', 503))
    await user.type(screen.getByLabelText('Message the assistant'), 'How much do I owe?')
    await user.click(screen.getByRole('button', { name: 'Send' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Ollama is unavailable.')
  })

  it('streams interim transcript into chat and leaves the final words editable', async () => {
    type SocketListener = (event: Event) => void
    class FakeWebSocket {
      static OPEN = 1
      static CLOSING = 2
      static latest: FakeWebSocket
      readyState = 0
      sent: Array<string | ArrayBuffer | Blob | ArrayBufferView> = []
      onmessage: ((event: MessageEvent) => void) | null = null
      onerror: ((event: Event) => void) | null = null
      onclose: ((event: CloseEvent) => void) | null = null
      listeners = new Map<string, SocketListener[]>()
      constructor(_url: string, _protocols: string[]) {
        FakeWebSocket.latest = this
        queueMicrotask(() => {
          this.readyState = FakeWebSocket.OPEN
          this.onopen?.(new Event('open'))
          this.listeners.get('open')?.forEach(listener => listener(new Event('open')))
        })
      }
      onopen: ((event: Event) => void) | null = null
      addEventListener(type: string, listener: SocketListener) { this.listeners.set(type, [...(this.listeners.get(type) || []), listener]) }
      send(data: string | ArrayBuffer | Blob | ArrayBufferView) { this.sent.push(data) }
      close() { this.readyState = 3; this.onclose?.(new CloseEvent('close')); this.listeners.get('close')?.forEach(listener => listener(new CloseEvent('close'))) }
      emit(payload: object) { this.onmessage?.({ data: JSON.stringify(payload) } as MessageEvent) }
    }
    class FakeAudioContext {
      sampleRate = 16_000
      state: AudioContextState = 'running'
      audioWorklet = { addModule: vi.fn().mockResolvedValue(undefined) }
      createMediaStreamSource() { return { connect: vi.fn(), disconnect: vi.fn() } }
      resume() { return Promise.resolve() }
      close() { this.state = 'closed'; return Promise.resolve() }
    }
    class FakeAudioWorkletNode {
      port = { onmessage: null as ((event: MessageEvent) => void) | null, postMessage: (data: unknown) => { if ((data as { type?: string }).type === 'flush') this.port.onmessage?.({ data: { type: 'flushed' } } as MessageEvent) } }
      connect = vi.fn()
      disconnect = vi.fn()
    }
    setAccessToken('voice-test-token')
    vi.stubGlobal('WebSocket', FakeWebSocket)
    vi.stubGlobal('AudioContext', FakeAudioContext)
    vi.stubGlobal('AudioWorkletNode', FakeAudioWorkletNode)
    Object.defineProperty(navigator, 'mediaDevices', { configurable: true, value: { getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [{ stop: vi.fn() }] }) } })
    renderAssistant()
    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: 'Record voice' }))
    expect(await screen.findByText('Speak now…')).toBeInTheDocument()
    await act(async () => FakeWebSocket.latest.emit({ type: 'partial', text: 'I paid twelve hundred rupees' }))
    expect(screen.getByText('I paid twelve hundred rupees')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Stop recording' }))
    expect(FakeWebSocket.latest.sent).toContain(JSON.stringify({ type: 'start', sample_rate: 16_000 }))
    expect(FakeWebSocket.latest.sent).toContain(JSON.stringify({ type: 'stop' }))
    await act(async () => FakeWebSocket.latest.emit({ type: 'final', text: 'I paid 1200 rupees for dinner.' }))
    expect(await screen.findByLabelText('Message the assistant')).toHaveValue('I paid 1200 rupees for dinner.')
    expect(screen.getByText('Transcript is editable. Review it before sending.')).toBeInTheDocument()
  })
})
