import { AlertTriangle, Download, HardDrive, Trash2, X } from 'lucide-react'
import { cancelDownload, removeModel } from '@/lib/actions'
import { ago } from '@/lib/format'
import type { ModelDownload, ModelsState, SwitchState } from '@/lib/types'
import { useState } from 'react'
import { Button } from '../ui/button'
import { Popover, PopoverContent, PopoverTrigger } from '../ui/menu'
import { Panel } from '../ui/misc'

const MODE_WORDS: Record<ModelsState['mode'], string> = {
  lazy: 'each model as it is first chosen, then kept',
  one: 'only the model that runs',
  all: 'every model of the hardware profile',
}

/** A preset's model being downloaded because a switch to it found it missing: progress, and a way to stop it. */
export function DownloadPanel({ d }: { d: ModelDownload }) {
  const total = d.total_gb ?? d.need_gb
  const done = Math.min(d.done_gb ?? 0, total)
  const share = total ? done / total : 0
  const failed = d.state === 'failed'
  const stopped = d.state === 'stopped'           // a restart stopped it: the next start resumes it
  const switching = d.state === 'switching'       // downloaded: its switch runs
  const finished = d.state === 'done'             // downloaded; its switch was taken back
  return (
    <Panel className="p-4" data-testid="model-download">
      <div className="flex items-start gap-3">
        {failed ? <AlertTriangle className="mt-0.5 size-4 text-error" aria-hidden /> : <Download className="mt-0.5 size-4 text-warn" aria-hidden />}
        <div className="min-w-0 flex-1">
          <p className="text-[13px] font-semibold">
            {failed ? `Downloading ${d.preset}'s model stopped` : `Downloading ${d.preset}'s model`}
            <span className="font-normal text-faint"> · {d.pack}, about {total} GB · started {ago(d.started_at)}</span>
          </p>
          <p className="mt-1 text-xs leading-relaxed text-muted">
            {failed
              ? `${d.error ?? 'It ended with an error.'} ${
                  d.error?.startsWith('downloaded, but') ? `The model is on the disk: switch to ${d.preset} again to try the switch.` : `Switching to ${d.preset} again resumes it; the finished files are kept.`
                }`
              : stopped
                ? `It was interrupted (Outcrop restarted): the next start resumes it, or switch to ${d.preset} again now.`
                : switching
                  ? `Downloaded: switching to ${d.preset} now.`
                  : finished
                    ? `Downloaded. Switch to ${d.preset} to use it.`
                : d.switch_after
                ? `Outcrop switches to ${d.preset} when it is ready${d.stopped?.length ? '' : '; the model that runs keeps answering meanwhile'}.`
                : `Another preset was chosen since: it finishes the download, and does not switch.`}
            {d.stopped?.length
              ? ` ${d.stopped.join(', ')} was stopped and its model deleted to make room: nothing answers until ${failed || stopped ? 'the download is resumed and ends' : 'then'}.`
              : ''}
          </p>
          {!failed && !finished && !switching ? (
            <div className="mt-3 grid gap-1">
              <div className="h-1.5 overflow-hidden rounded-full bg-line" role="progressbar" aria-valuemin={0} aria-valuemax={total} aria-valuenow={done} aria-label="downloaded, in GB">
                <div className="h-full rounded-full bg-warn transition-[width]" style={{ width: `${Math.round(share * 100)}%` }} />
              </div>
              <p className="num text-[11px] text-faint">
                {done} of about {total} GB{d.step ? ` · ${d.step}` : ''}
              </p>
            </div>
          ) : null}
        </div>
        <Button variant="ghost" size="sm" onClick={() => cancelDownload(false, failed || finished)} disabled={switching || !!d.switching} data-testid="cancel-download">
          <X /> {failed || finished ? 'Dismiss' : 'Stop'}
        </Button>
      </div>
    </Panel>
  )
}

/** A switch refused because the disk has no room for the model: what could be removed to make room. */
export function NoRoomPanel({ sw, models, onDismiss }: { sw: SwitchState; models?: ModelsState; onDismiss: () => void }) {
  // what the refusal named, less what has been removed since (the presets data says what is still on the disk)
  const removable = (sw.removable ?? []).filter((r) => !models || models.packs[r.pack]?.removable)
  return (
    <Panel className="p-4" data-testid="no-room">
      <div className="flex items-start gap-3">
        <HardDrive className="mt-0.5 size-4 text-error" aria-hidden />
        <div className="min-w-0 flex-1">
          <p className="text-[13px] font-semibold">No room for {sw.to}'s model</p>
          <p className="mt-1 text-xs leading-relaxed text-muted">{sw.error}</p>
          {removable.length ? (
            <div className="mt-3 flex flex-wrap gap-2">
              {removable.map((r) => (
                <RemoveButton
                  key={r.pack}
                  pack={r.pack}
                  gb={r.gb}
                  partial={r.partial}
                  variant="secondary"
                  label={`Remove ${r.partial ? 'the partial download of ' : ''}${r.pack} (${r.gb} GB${r.presets.length ? `: ${r.presets.join(', ')}` : ''})`}
                />
              ))}
            </div>
          ) : null}
        </div>
        <Button variant="ghost" size="sm" onClick={onDismiss} aria-label="Dismiss">
          <X />
        </Button>
      </div>
    </Panel>
  )
}

/** Models to keep, in one line, with the free disk. */
export function ModelsLine({ m }: { m: ModelsState }) {
  return (
    <p className="text-xs text-faint">
      Models kept: {MODE_WORDS[m.mode]} (Settings, Models to keep) · {m.free_gb} GB free
    </p>
  )
}

/** Remove a model's files, after a confirm (up to 242 GB, downloaded again when a preset that runs it is chosen). */
export function RemoveButton({ pack, gb, partial, label, variant = 'ghost' }: { pack: string; gb: number; partial?: boolean; label?: string; variant?: 'ghost' | 'secondary' }) {
  const [open, setOpen] = useState(false)
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button variant={variant} size="sm">
          <Trash2 /> {label ?? (partial ? 'Remove partial download' : 'Remove model')}
        </Button>
      </PopoverTrigger>
      <PopoverContent align="start" className="w-72">
        <p className="text-[13px] font-semibold">{partial ? `Remove what the stopped download of ${pack} left?` : `Remove the ${pack} model?`}</p>
        <p className="mt-1 text-xs leading-relaxed text-muted">
          It frees about {gb} GB. Every preset that runs it downloads it {partial ? 'from the start' : 'again'} when switched to.
        </p>
        <Button
          className="mt-3"
          variant="primary"
          size="sm"
          onClick={() => {
            setOpen(false)
            void removeModel(pack)
          }}
        >
          Remove
        </Button>
      </PopoverContent>
    </Popover>
  )
}
