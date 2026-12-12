import { useEffect, useRef, useState, type FormEvent } from 'react'
import { Bot, Check, LoaderCircle, Mic, Send, Square, X } from 'lucide-react'
import { PageHeader } from '../components/ui/PageHeader'
import { api, ApiError, getAccessToken, getApiWebSocketUrl } from '../services/api'

type Preview = { action: string; group: string; description: string; amount: string; currency: string; payer: string; recipient?: string; split_type: string; expense_date: string; participants: Array<{ name: string; amount: string }>; current_description?: string; current_amount?: string; available_amount?: string; settlement_status?: string }
type Reply = { message: string; intent?: string; missing_fields?: string[]; clarification_options?: Array<{ id?: string; name?: string; group_name?: string; members?: Array<{ id: string; name: string }> }>; pending_action_id?: string; action_preview?: Preview; confirmation_required?: boolean; data?: unknown; sources?: string[] }
type ChatItem = { role: 'user' | 'assistant'; reply?: Reply; text: string; pendingId?: string; preview?: Preview; actionState?: string }
type StoredMessage = { role: 'user' | 'assistant'; content: string }

export function AIAssistantPage() {
  const [items, setItems] = useState<ChatItem[]>([{ role: 'assistant', text: 'Hi! Ask about your balances or recent expenses, or describe an expense to prepare it for confirmation.' }])
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [conversationId, setConversationId] = useState<string>()
  const [voicePhase, setVoicePhase] = useState<'idle' | 'connecting' | 'recording' | 'finalizing'>('idle')
  const [liveTranscript, setLiveTranscript] = useState('')
  const [recordingElapsed, setRecordingElapsed] = useState(0)
  const voiceSocketRef = useRef<WebSocket | undefined>(undefined)
  const voiceStreamRef = useRef<MediaStream | undefined>(undefined)
  const audioContextRef = useRef<AudioContext | undefined>(undefined)
  const audioSourceRef = useRef<MediaStreamAudioSourceNode | undefined>(undefined)
  const audioNodeRef = useRef<AudioWorkletNode | undefined>(undefined)
  const legacyRecorderRef = useRef<MediaRecorder | undefined>(undefined)
  const legacyChunksRef = useRef<Blob[]>([])
  const voiceModeRef = useRef<'stream' | 'upload'>('stream')
  const voiceFinishedRef = useRef(false)
  const voiceStopRequestedRef = useRef(false)
  const voiceStopSentRef = useRef(false)
  const voiceFlushTimeoutRef = useRef<number | undefined>(undefined)
  const liveTranscriptRef = useRef('')
  const recordingStartedAtRef = useRef(0)
  const recording = voicePhase === 'recording'

  useEffect(() => {
    let active = true
    void api.get<{ data: Array<{ id: string }> }>('/ai/conversations').then(async response => {
      const first = response.data[0]
      if (!first) return
      const detail = await api.get<{ data: { id: string; messages: StoredMessage[]; actions: Array<{ id: string; status: string }> } }>(`/ai/conversations/${first.id}`)
      if (!active) return
      setConversationId(detail.data.id)
      const actionStates = new Map(detail.data.actions.map(action => [action.id, action.status]))
      const restored: ChatItem[] = detail.data.messages.map(entry => {
        if (entry.role === 'user') return { role: 'user', text: entry.content }
        try {
          const reply = JSON.parse(entry.content) as Reply & { execution_result?: { result?: Record<string, string> } }
          const result = reply.execution_result?.result
          const text = result && 'description' in result ? `${result.description} - ${result.currency || ''} ${result.total_amount || result.amount || ''} saved.` : reply.message || 'Assistant response'
          return { role: 'assistant', text, reply, pendingId: reply.pending_action_id, preview: reply.action_preview,
            actionState: reply.pending_action_id ? actionStates.get(reply.pending_action_id) : undefined }
        } catch { return { role: 'assistant', text: entry.content } }
      })
      setItems(restored.length ? restored : [{ role: 'assistant', text: 'Ask about balances or expenses, or describe a financial action to prepare it for confirmation.' }])
    }).catch(() => { /* New conversations remain available if history cannot load. */ })
    return () => { active = false; voiceFinishedRef.current = true; window.clearTimeout(voiceFlushTimeoutRef.current); releaseVoiceCapture(); voiceSocketRef.current?.close() }
  }, [])

  useEffect(() => {
    if (!recording) return
    const updateElapsed = () => setRecordingElapsed(Math.floor((Date.now() - recordingStartedAtRef.current) / 1000))
    updateElapsed()
    const timer = window.setInterval(updateElapsed, 250)
    return () => window.clearInterval(timer)
  }, [recording])

  async function sendText(value: string) {
    const text = value.trim()
    if (!text || busy) return
    setError(''); setBusy(true); setMessage('')
    setItems(current => [...current, { role: 'user', text }])
    try {
      const response = await api.post<{ data: Reply & { conversation_id: string } }>('/ai/chat', { message: text, conversation_id: conversationId })
      setConversationId(response.data.conversation_id)
      setItems(current => [...current, { role: 'assistant', text: response.data.message, reply: response.data, pendingId: response.data.pending_action_id, preview: response.data.action_preview }])
    } catch (cause) {
      const safeMessage = cause instanceof ApiError ? cause.message : 'The request could not be completed.'
      setError(safeMessage)
    } finally { setBusy(false) }
  }

  async function send(event?: FormEvent) {
    event?.preventDefault()
    await sendText(message)
  }

  function releaseVoiceCapture() {
    if (legacyRecorderRef.current) {
      const recorder = legacyRecorderRef.current
      recorder.ondataavailable = null
      recorder.onstop = null
      if (recorder.state === 'recording') recorder.stop()
      legacyRecorderRef.current = undefined
    }
    if (audioNodeRef.current) {
      audioNodeRef.current.port.onmessage = null
      try { audioNodeRef.current.disconnect() } catch { /* Already disconnected. */ }
      audioNodeRef.current = undefined
    }
    if (audioSourceRef.current) {
      try { audioSourceRef.current.disconnect() } catch { /* Already disconnected. */ }
      audioSourceRef.current = undefined
    }
    voiceStreamRef.current?.getTracks().forEach(track => track.stop())
    voiceStreamRef.current = undefined
    const context = audioContextRef.current
    audioContextRef.current = undefined
    if (context && context.state !== 'closed') void context.close()
  }

  function failVoice(message: string) {
    if (voiceFinishedRef.current) return
    voiceFinishedRef.current = true
    window.clearTimeout(voiceFlushTimeoutRef.current)
    const draft = liveTranscriptRef.current.trim()
    if (draft) setMessage(draft)
    setError(message)
    setLiveTranscript('')
    liveTranscriptRef.current = ''
    setVoicePhase('idle')
    setBusy(false)
    releaseVoiceCapture()
    const socket = voiceSocketRef.current
    voiceSocketRef.current = undefined
    if (socket && socket.readyState < WebSocket.CLOSING) socket.close()
  }

  async function startRecording() {
    const token = getAccessToken()
    if (!token) { setError('Sign in again before using voice input.'); return }
    if (!navigator.mediaDevices?.getUserMedia) {
      setError('Microphone input is not supported in this browser. Use the text box instead.')
      return
    }
    if (typeof AudioWorkletNode === 'undefined' || typeof AudioContext === 'undefined') {
      await startUploadFallback()
      return
    }
    setError('')
    setBusy(true)
    setVoicePhase('connecting')
    setLiveTranscript('')
    liveTranscriptRef.current = ''
    voiceFinishedRef.current = false
      voiceModeRef.current = 'stream'
    voiceStopRequestedRef.current = false
    voiceStopSentRef.current = false
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } })
      voiceStreamRef.current = stream
      let audioContext: AudioContext
      try { audioContext = new AudioContext({ sampleRate: 16_000 }) }
      catch { audioContext = new AudioContext() }
      audioContextRef.current = audioContext
      const workletUrl = URL.createObjectURL(new Blob([createVoiceProcessorSource()], { type: 'text/javascript' }))
      try { await audioContext.audioWorklet.addModule(workletUrl) }
      finally { URL.revokeObjectURL(workletUrl) }

      const socket = new WebSocket(getApiWebSocketUrl('/ai/voice/stream'), ['splitmate.ai.voice.v1', token])
      socket.binaryType = 'arraybuffer'
      voiceSocketRef.current = socket
      socket.onmessage = event => {
        let payload: { type?: string; text?: string; message?: string }
        try { payload = JSON.parse(String(event.data)) as typeof payload }
        catch { failVoice('The live transcript response was invalid.'); return }
        if (payload.type === 'partial') {
          const text = payload.text || ''
          liveTranscriptRef.current = text
          setLiveTranscript(text)
        } else if (payload.type === 'final') {
          voiceFinishedRef.current = true
          const transcript = payload.text?.trim() || ''
          if (transcript) setMessage(transcript)
          else setError('No clear speech was detected. Try recording again in a quiet place.')
          setLiveTranscript('')
          liveTranscriptRef.current = ''
          setVoicePhase('idle')
          setBusy(false)
          releaseVoiceCapture()
          voiceSocketRef.current = undefined
          socket.close()
        } else if (payload.type === 'error') failVoice(payload.message || 'Live transcription failed. Try again or use the text box.')
      }
      socket.onerror = () => failVoice('Live transcription disconnected. Your recognized words were kept in the message box.')
      socket.onclose = () => {
        if (!voiceFinishedRef.current) failVoice('Live transcription disconnected. Your recognized words were kept in the message box.')
      }
      await new Promise<void>((resolve, reject) => {
        const openTimeout = window.setTimeout(() => reject(new Error('Voice connection timed out.')), 10_000)
        socket.addEventListener('open', () => { window.clearTimeout(openTimeout); resolve() }, { once: true })
        socket.addEventListener('close', () => { window.clearTimeout(openTimeout); reject(new Error('Voice connection closed.')) }, { once: true })
        socket.addEventListener('error', () => { window.clearTimeout(openTimeout); reject(new Error('Voice connection failed.')) }, { once: true })
      })
      socket.send(JSON.stringify({ type: 'start', sample_rate: audioContext.sampleRate }))

      const source = audioContext.createMediaStreamSource(stream)
      const node = new AudioWorkletNode(audioContext, 'splitmate-voice-capture', { numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1], channelCount: 1 })
      audioSourceRef.current = source
      audioNodeRef.current = node
      node.port.onmessage = messageEvent => {
        if (socket.readyState !== WebSocket.OPEN) return
        if (messageEvent.data instanceof ArrayBuffer) socket.send(messageEvent.data)
        else if (messageEvent.data?.type === 'flushed' && voiceStopRequestedRef.current) sendVoiceStop(socket)
      }
      source.connect(node)
      node.connect(audioContext.destination)
      await audioContext.resume()
      recordingStartedAtRef.current = Date.now()
      setRecordingElapsed(0)
      setBusy(false)
      setVoicePhase('recording')
    } catch (cause) {
      const message = cause instanceof Error && cause.name === 'NotAllowedError'
        ? 'Microphone permission was denied. Allow microphone access and try again.'
        : cause instanceof Error && cause.message === 'Voice connection timed out.'
          ? cause.message
          : 'Could not start live voice input. Check microphone access and try again.'
      failVoice(message)
    }
  }

  function stopRecording() {
    if (voicePhase !== 'recording') return
    setVoicePhase('finalizing')
    setBusy(true)
    if (voiceModeRef.current === 'upload') {
      if (legacyRecorderRef.current?.state === 'recording') legacyRecorderRef.current.stop()
      return
    }
    const socket = voiceSocketRef.current
    const node = audioNodeRef.current
    if (!socket || socket.readyState !== WebSocket.OPEN || !node) {
      failVoice('Live transcription disconnected. Your recognized words were kept in the message box.')
      return
    }
    voiceStopRequestedRef.current = true
    node.port.postMessage({ type: 'flush' })
    voiceFlushTimeoutRef.current = window.setTimeout(() => sendVoiceStop(socket), 500)
  }

  async function startUploadFallback() {
    if (typeof MediaRecorder === 'undefined') {
      setError('Live voice input is not supported in this browser. Use the text box instead.')
      return
    }
    setBusy(true)
    setVoicePhase('connecting')
    setError('')
    setLiveTranscript('')
    liveTranscriptRef.current = ''
    voiceFinishedRef.current = false
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      voiceStreamRef.current = stream
      const recorder = new MediaRecorder(stream)
      legacyRecorderRef.current = recorder
      legacyChunksRef.current = []
      voiceModeRef.current = 'upload'
      recorder.ondataavailable = event => { if (event.data.size) legacyChunksRef.current.push(event.data) }
      recorder.onstop = async () => {
        setVoicePhase('finalizing')
        setBusy(true)
        releaseVoiceCapture()
        legacyRecorderRef.current = undefined
        const blob = new Blob(legacyChunksRef.current, { type: recorder.mimeType || 'audio/webm' })
        legacyChunksRef.current = []
        try {
          if (!blob.size) throw new Error('No audio was recorded. Try again.')
          const form = new FormData()
          const extension = recorder.mimeType.includes('webm') ? 'webm' : 'audio'
          form.append('file', new File([blob], `recording.${extension}`, { type: recorder.mimeType || 'audio/webm' }))
          const response = await api.upload<{ data: { transcript: string } }>('/ai/voice/transcribe', form)
          setMessage(response.data.transcript)
        } catch (cause) {
          setError(cause instanceof ApiError ? cause.message : cause instanceof Error ? cause.message : 'Audio transcription failed.')
        } finally {
          voiceFinishedRef.current = true
          setLiveTranscript('')
          liveTranscriptRef.current = ''
          setVoicePhase('idle')
          setBusy(false)
        }
      }
      recorder.start()
      setBusy(false)
      setVoicePhase('recording')
      recordingStartedAtRef.current = Date.now()
      setRecordingElapsed(0)
    } catch (cause) {
      releaseVoiceCapture()
      setVoicePhase('idle')
      setBusy(false)
      setError(cause instanceof Error && cause.name === 'NotAllowedError'
        ? 'Microphone permission was denied. Allow microphone access and try again.'
        : 'Could not start recording. Check microphone access and try again.')
    }
  }

  function sendVoiceStop(socket: WebSocket) {
    if (voiceStopSentRef.current) return
    voiceStopSentRef.current = true
    window.clearTimeout(voiceFlushTimeoutRef.current)
    releaseVoiceCapture()
    if (socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ type: 'stop' }))
  }

  function newConversation() {
    setConversationId(undefined)
    setItems([{ role: 'assistant', text: 'Hi! Ask about your balances or recent expenses, or describe a financial action to prepare it for confirmation.' }])
    setMessage(''); setError('')
  }

  async function decide(item: ChatItem, decision: 'confirm' | 'cancel') {
    if (!item.pendingId || busy) return
    setBusy(true); setError('')
    try {
      if (decision === 'cancel') {
        await api.post(`/ai/actions/${item.pendingId}/cancel`)
        setItems(current => current.map(row => row.pendingId === item.pendingId ? { ...row, actionState: 'cancelled' } : row))
        setItems(current => [...current, { role: 'assistant', text: 'The pending action was cancelled.' }])
      } else {
        const result = await api.post<{ data: { result: { description?: string; total_amount?: string; amount?: string; currency?: string; status?: string }; duplicate?: boolean } }>(`/ai/actions/${item.pendingId}/confirm`)
        const saved = result.data.result
        const detail = saved.description ? `${saved.description} — ${saved.currency} ${saved.total_amount}` : `Settlement — ${saved.currency} ${saved.amount}`
        const outcome = saved.status === 'pending' ? 'was proposed and is waiting for the recipient to confirm' : 'was recorded successfully'
        setItems(current => current.map(row => row.pendingId === item.pendingId ? { ...row, actionState: 'executed' } : row))
        setItems(current => [...current, { role: 'assistant', text: `${detail} ${outcome}${result.data.duplicate ? ' (this action was already completed)' : ''}.` }])
      }
    } catch (cause) { setError(cause instanceof ApiError ? cause.message : 'The action could not be completed.') }
    finally { setBusy(false) }
  }

  return <><PageHeader title="AI assistant" description="Ask about your SplitMate data or prepare an expense in plain language." action={<button className="button button-outline" type="button" onClick={newConversation} disabled={busy || recording}>New chat</button>} />
    <section className="ai-chat-panel" aria-label="SplitMate AI conversation">
      <div className="ai-chat-history" aria-live="polite">{items.map((item, index) => <article className={`ai-message ai-message-${item.role}`} key={index}><div className="ai-message-icon">{item.role === 'assistant' ? <Bot size={17}/> : 'You'}</div><div className="ai-message-body"><p>{item.text}</p>{item.reply?.missing_fields?.length ? <small>Needed: {item.reply.missing_fields.join(', ')}</small> : null}{item.reply?.sources?.length ? <small>Sources: {item.reply.sources.join(', ')}</small> : null}{item.reply?.clarification_options?.map((option, i) => option.members?.length ? <span className="ai-option-group" key={option.id || i}>{option.members.map(person => <button type="button" className="ai-option ai-option-button" key={person.id} onClick={() => void sendText(person.name)}>{person.name}</button>)}</span> : <button type="button" className="ai-option ai-option-button" key={option.id || i} onClick={() => void sendText(option.group_name ? `The ${option.name} expense in ${option.group_name}` : option.name || '')}>{option.group_name ? `${option.name || 'Expense'} · ${option.group_name}` : option.name}</button>)}{item.preview && <div className="ai-preview"><h3>{item.preview.action}</h3><dl><dt>Description</dt><dd>{item.preview.description}</dd><dt>Group</dt><dd>{item.preview.group}</dd><dt>Amount</dt><dd>{item.preview.currency} {item.preview.amount}</dd><dt>Paid by</dt><dd>{item.preview.payer}</dd>{item.preview.recipient && <><dt>Received by</dt><dd>{item.preview.recipient}</dd></>}{item.preview.current_description && <><dt>Current description</dt><dd>{item.preview.current_description}</dd></>}{item.preview.current_amount && <><dt>Current amount</dt><dd>{item.preview.currency} {item.preview.current_amount}</dd></>}{item.preview.available_amount && <><dt>Available balance</dt><dd>{item.preview.currency} {item.preview.available_amount}</dd></>}<dt>Details</dt><dd>{item.preview.split_type}</dd>{item.preview.participants.map(person => <div className="ai-preview-share" key={person.name}><dt>{person.name}</dt><dd>{item.preview?.currency} {person.amount}</dd></div>)}</dl>{item.preview.settlement_status && <p>{item.preview.settlement_status}</p>}<small>Date: {item.preview.expense_date}</small>{item.pendingId && (item.actionState === 'pending' || !item.actionState) ? <div className="ai-preview-actions"><button type="button" className="button button-primary" onClick={() => void decide(item, 'confirm')} disabled={busy}><Check size={16}/>Confirm action</button><button type="button" className="button button-outline" onClick={() => void decide(item, 'cancel')} disabled={busy}><X size={16}/>Cancel</button></div> : item.actionState && <small>Action {item.actionState}</small>}</div>}</div></article>)}{voicePhase !== 'idle' && <article className={`ai-message ai-message-user ai-live-voice ${recording ? 'ai-live-voice-recording' : ''}`} role="status" aria-live="polite"><div className="ai-message-icon">You</div><div className="ai-message-body"><div className="ai-voice-status"><span className="ai-voice-live-dot" />{voicePhase === 'connecting' ? 'Connecting microphone…' : voicePhase === 'finalizing' ? 'Finalizing transcript…' : <>Listening · {formatRecordingTime(recordingElapsed)}<span className="ai-voice-wave" aria-hidden="true">{[0, 1, 2, 3, 4, 5, 6].map(bar => <i key={bar} style={{ animationDelay: `${bar * 90}ms` }} />)}</span></>}</div><p>{liveTranscript || (recording ? 'Speak now…' : voicePhase === 'connecting' ? 'Allow microphone access if prompted.' : 'Finishing the recognized words…')}</p></div></article>}</div>
      {error && <p className="inline-error" role="alert">{error}</p>}
      {message && <p className="ai-transcript-hint">Transcript is editable. Review it before sending.</p>}
      <form className="ai-chat-form" onSubmit={send}><label className="sr-only" htmlFor="ai-message">Message the assistant</label><textarea id="ai-message" value={message} onChange={event => setMessage(event.target.value)} onKeyDown={event => { if (event.key !== 'Enter' || event.shiftKey || event.nativeEvent.isComposing) return; event.preventDefault(); if (!busy && !recording && message.trim()) void sendText(message) }} placeholder="For example: I paid ₹1,200 for dinner in Goa Trip" maxLength={4000} rows={2} disabled={busy || recording}/><button type="button" className="button button-outline" onClick={() => recording ? stopRecording() : void startRecording()} disabled={busy && !recording} aria-label={recording ? 'Stop recording' : 'Record voice'}>{recording ? <><Square size={16}/>Stop</> : <><Mic size={16}/>Voice</>}</button><button type="submit" className="button button-primary" disabled={busy || recording || !message.trim()}>{busy ? <LoaderCircle className="spin" size={17}/> : <Send size={17}/>}Send</button></form>
    </section>
  </>
}

function formatRecordingTime(seconds: number) {
  const minutes = Math.floor(seconds / 60).toString().padStart(2, '0')
  const remainder = (seconds % 60).toString().padStart(2, '0')
  return `${minutes}:${remainder}`
}

function createVoiceProcessorSource() {
  return `class SplitmateVoiceCapture extends AudioWorkletProcessor {
    constructor() {
      super();
      this.buffer = new Float32Array(4096);
      this.offset = 0;
      this.stopping = false;
      this.port.onmessage = event => {
        if (event.data && event.data.type === 'flush') {
          this.stopping = true;
          this.flush();
          this.port.postMessage({ type: 'flushed' });
        }
      };
    }
    flush() {
      if (!this.offset) return;
      const chunk = this.buffer.slice(0, this.offset);
      this.port.postMessage(chunk.buffer, [chunk.buffer]);
      this.buffer = new Float32Array(4096);
      this.offset = 0;
    }
    process(inputs, outputs) {
      const input = inputs[0] && inputs[0][0];
      if (input && !this.stopping) {
        let cursor = 0;
        while (cursor < input.length) {
          const count = Math.min(this.buffer.length - this.offset, input.length - cursor);
          this.buffer.set(input.subarray(cursor, cursor + count), this.offset);
          cursor += count;
          this.offset += count;
          if (this.offset === this.buffer.length) this.flush();
        }
      }
      for (const output of outputs) for (const channel of output) channel.fill(0);
      return true;
    }
  }
  registerProcessor('splitmate-voice-capture', SplitmateVoiceCapture);`
}
