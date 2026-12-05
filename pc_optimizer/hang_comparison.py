"""Preserved hang episodes and measured condition comparisons, without tuning."""
from collections import deque
from datetime import datetime
import html
import json
import math
import os
from pathlib import Path
import time
import uuid

from . import store

REVISION = '20261110.1'
MAX_ROWS = 180


def epoch(row):
    try:
        return datetime.fromisoformat(row['timestamp']).timestamp()
    except (KeyError, ValueError, TypeError):
        return None


def numbers(values):
    values = [v for v in values if type(v) in (int, float) and math.isfinite(v)]
    return {'count':len(values), 'min':min(values), 'max':max(values),
            'mean':round(sum(values)/len(values), 3)} if values else {'count':0, 'min':None, 'max':None, 'mean':None}


def summarize(rows):
    def metric(key, fallback=None):
        return numbers((r.get('attribution') or {}).get(key, fallback(r) if fallback else None) for r in rows)
    disks = sorted({key for r in rows for key in (r.get('attribution') or {}).get('disks', {})})
    return {
        'sample_count':len(rows),
        'system_cpu_pct':metric('cpu_total_pct',lambda r:(r.get('system',{}).get('cpu') or {}).get('percent')),
        'cores_at_95_pct':metric('cpu_cores_at_95pct'),
        'cpu_ready_queue':metric('cpu_ready_queue'),
        'ram_available_mb':metric('ram_available_mb',lambda r:(r.get('system',{}).get('ram') or {}).get('available_mb')),
        'commit_pct':metric('commit_pct'),
        'hard_fault_reads_s':metric('hard_fault_reads_s'),
        'game_rss_mb':numbers(r.get('process_rss_mb') for r in rows),
        'busiest_game_thread_pct':numbers(r.get('busiest_thread_cpu_pct') for r in rows),
        'gpu_util_pct':numbers((r.get('system',{}).get('vram') or {}).get('gpu_util') for r in rows),
        'foreground_samples':sum(r.get('window_foreground') is True for r in rows),
        'minimized_samples':sum(r.get('window_minimized') is True for r in rows),
        'measured_fps':numbers((r.get('frame_observation') or {}).get('avg_fps') for r in rows
            if (r.get('frame_observation') or {}).get('fps_source')=='PresentMon / MsBetweenPresents'),
        'frame_p99_ms':numbers((r.get('frame_observation') or {}).get('frame_time_p99_ms') for r in rows
            if (r.get('frame_observation') or {}).get('fps_source')=='PresentMon / MsBetweenPresents'),
        'disks':{disk:{field:numbers((r.get('attribution') or {}).get('disks',{}).get(disk,{}).get(field) for r in rows)
                      for field in ('busy_pct','queue','read_latency_ms','write_latency_ms','read_mb_s','write_mb_s')}
                 for disk in disks}}


def compare(rows, started, recovered=None):
    before=[r for r in rows if epoch(r) is not None and epoch(r)<started]
    during=[r for r in rows if epoch(r) is not None and epoch(r)>=started and (recovered is None or epoch(r)<recovered)]
    after=[r for r in rows if recovered is not None and epoch(r) is not None and epoch(r)>=recovered]
    return {'before':summarize(before),'during':summarize(during),'after':summarize(after),
            'result':'window_response_recovered' if len(after)>=3 else 'awaiting_recovery_samples',
            'fps_result':'linked_measured_samples' if any((r.get('frame_observation') or {}).get('fps_source')=='PresentMon / MsBetweenPresents' for r in rows) else 'no_measured_frames_available',
            'causation':'Conditions and policy observations are correlated. Window recovery alone does not prove that a repair caused it or that gameplay is smooth.'}


def capture_observation(pid,now=None):
    now=time.time() if now is None else now
    try:
        path=store.DATA_DIR/'gmod-incident-recorder.json'
        if path.stat().st_size>128*1024:return None
        value=json.loads(path.read_text())
        if value.get('game_pid')!=pid or not value.get('active') or not 0<=now-datetime.fromisoformat(value['time']).timestamp()<=20:return None
        return {k:value.get(k) for k in ('time','fps_source','avg_fps','frame_time_p99_ms','last_frame_age_seconds',
            'frame_capture_status','capture_revision','capture_recovery')}
    except (OSError,ValueError,KeyError,TypeError,AttributeError):return None


def repair_observation(now=None):
    """Read bounded, fresh local state. Never infer a new action from an enabled setting."""
    now=time.time() if now is None else now
    result={}
    for key,relative in [('controller','game-state.json'),('gmod','gmod-watch/latest.json'),
                         ('capture','gmod-capture-recovery.json')]:
        try:
            path=store.DATA_DIR/relative
            if path.stat().st_size>256*1024:continue
            data=json.loads(path.read_text(encoding='utf-8'))
            if key=='controller':
                age=now-float(data['heartbeat_epoch'])
                if not 0<=age<=30:continue
                enforcement=data.get('enforcement') or {}
                result[key]={'controller_pid':data.get('controller_pid'),'heartbeat':data.get('heartbeat'),
                    'game_active':data.get('game_active'),'status':enforcement.get('status'),
                    'aggressive_paging':enforcement.get('aggressive_paging'),
                    'memory_relief':enforcement.get('memory_relief'),
                    'game_first_scheduling':enforcement.get('game_first_scheduling'),
                    'applied_count':enforcement.get('applied_count'),
                    'failed_count':enforcement.get('failed_count'),
                    'game_priorities':enforcement.get('games'),
                    'network_status':{k:(data.get('network') or {}).get(k) for k in ('status','qos_applied','rclone')}}
            else:
                stamp=data.get('time_utc') if key=='gmod' else data.get('time')
                if not 0<=now-datetime.fromisoformat(stamp).timestamp()<=120:continue
                result[key]=({'automatic_repair':data.get('automatic_repair'),
                    'validation':data.get('validation'),
                    'console_status':data.get('console',{}).get('status'),
                    'console_counts':data.get('console',{}).get('counts',{})} if key=='gmod' else data)
        except (OSError,ValueError,TypeError,KeyError,AttributeError):
            continue
    return result


def write_episode(directory, report):
    directory=Path(directory)
    stem=report['episode_id']
    store._atomic_write(directory/(stem+'.json'),report)
    comparison=report['comparison']
    summary=(f"Game PID {report['game_pid']} has a recorded hang episode spanning {report['observed_hang_seconds']:.1f} seconds. "
             + ('Recovery observations are complete.' if report['complete'] else 'This episode is still open or its recovery observation was interrupted.'))
    payload=json.dumps(report,indent=2,ensure_ascii=True)
    table=[]
    for label in ('before','during','after'):
        row=comparison[label]
        table.append([label,str(row['sample_count']),str(row['system_cpu_pct']['max']),str(row['ram_available_mb']['min'])])
    md='# Game hang conditions\n\n'+summary+'\n\n'+comparison['causation']+'\n\n| Period | Samples | Maximum CPU percent | Minimum available RAM MiB |\n| --- | --- | --- | --- |\n'
    md+=''.join('| '+' | '.join(r)+' |\n' for r in table)+'\n## Full evidence\n\n```json\n'+payload+'\n```\n'
    chart='<svg viewBox="0 0 680 160" role="img" aria-label="Maximum CPU utilization before, during and after the hang">'
    for i,label in enumerate(('before','during','after')):
        value=comparison[label]['system_cpu_pct']['max']
        y=10+i*50
        chart+=f'<text x="0" y="{y+23}" fill="currentColor">{label}</text>'
        if value is None:
            chart+=f'<text x="100" y="{y+23}" fill="currentColor">Unavailable</text>'
        else:
            chart+=f'<rect x="100" y="{y}" width="{max(0,min(100,value))*4.8}" height="30" fill="#6f8fff"/><text x="600" y="{y+23}" fill="currentColor">{value:.1f}%</text>'
    chart+='</svg>'
    page='<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Game hang conditions</title><style>:root{color-scheme:light dark}body{font:16px/1.55 system-ui;max-width:960px;margin:30px auto;padding:20px}svg{width:100%;height:auto}pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px}td,th{border:1px solid #8886;padding:8px}table{border-collapse:collapse}</style><h1>Game hang conditions</h1><p>'+html.escape(summary)+'</p><p>'+html.escape(comparison['causation'])+'</p>'+chart
    page+='<table><tr><th>Period</th><th>Samples</th><th>Maximum CPU percent</th><th>Minimum available RAM MiB</th></tr>'+''.join('<tr>'+''.join('<td>'+html.escape(x)+'</td>' for x in r)+'</tr>' for r in table)+'</table><h2>Full evidence</h2><pre>'+html.escape(payload)+'</pre></html>'
    for suffix,text in [('md',md),('html',page)]:
        path=directory/(stem+'.'+suffix)
        temporary=path.with_suffix(path.suffix+'.tmp')
        temporary.write_text(text,encoding='utf-8')
        temporary.replace(path)


class EpisodeRecorder:
    def __init__(self,directory,threshold=3):
        self.directory=Path(directory)/'episodes'
        self.threshold=threshold
        self.before=deque(maxlen=6)
        self.current=None
        self.status_at=0

    def observe(self,row):
        now=epoch(row)
        if now is None:return
        hung=row.get('window_responding') is False
        if now>=self.status_at:
            store._atomic_write(self.directory.parent/'comparison-status.json',{
                'time':row['timestamp'],'owner_pid':os.getpid(),'game_pid':row.get('game_pid'),
                'revision':REVISION,'window_responding':row.get('window_responding'),
                'episode_id':self.current['episode_id'] if self.current else None,
                'system_cpu_pct':(row.get('attribution') or {}).get('cpu_total_pct'),
                'frame_source':(row.get('frame_observation') or {}).get('fps_source','unavailable')})
            self.status_at=now+30
        current=self.current
        if current is None and hung:
            current=self.current={'episode_id':datetime.fromtimestamp(now).strftime('%Y%m%d-%H%M%S-')+uuid.uuid4().hex[:8],
                'game_pid':row.get('game_pid'),'started_epoch':now,'recovered_epoch':None,
                'samples':[r for r in self.before if now-epoch(r)<=15],
                'hung_samples':0,'last_write':0,'truncated_samples':0,
                'repair_observations':[{'time':row['timestamp'],'phase':'onset','state':repair_observation()}]}
        if current is not None:
            current['samples'].append(row)
            if len(current['samples'])>MAX_ROWS:
                # Keep the initial baseline and record the gap explicitly.
                del current['samples'][min(6,len(current['samples'])-1)]
                current['truncated_samples']+=1
            if hung:
                current['hung_samples']+=1
                current['recovered_epoch']=None
            elif row.get('window_responding') is True and current['recovered_epoch'] is None:
                current['recovered_epoch']=now
            elif row.get('window_responding') is not True:
                current['recovered_epoch']=None
            exited=row.get('process_status')=='exited'
            complete=current['recovered_epoch'] is not None and now-current['recovered_epoch']>=15
            if current['hung_samples']>=self.threshold and (complete or exited or now-current['last_write']>=30):
                self._save(now,complete,exited)
            if complete or exited:
                self.current=None
        self.before.append(row)

    def _save(self,now,complete=False,exited=False):
        current=self.current
        current['repair_observations'].append({'time':datetime.fromtimestamp(now).astimezone().isoformat(),
            'phase':'after' if current['recovered_epoch'] is not None else 'during',
            'state':repair_observation()})
        current['repair_observations']=current['repair_observations'][-60:]
        report={k:v for k,v in current.items() if k!='last_write'}
        report.update(revision=REVISION,recorded_at=datetime.fromtimestamp(now).astimezone().isoformat(),
            observed_hang_seconds=max(0,(current['recovered_epoch'] or now)-current['started_epoch']),
            complete=complete,process_exited=exited,
            comparison=compare(current['samples'],current['started_epoch'],current['recovered_epoch']),
            limits='Samples are five seconds apart. Brief recurrences within fifteen seconds share one episode. Up to 180 rows and 60 policy observations are retained per episode; dropped rows are counted. Unknown measurements remain unavailable. Policy state is not proof that a new action ran. No game memory or chat is read.')
        write_episode(self.directory,report)
        current['last_write']=now

    def finish(self):
        if self.current and self.current['hung_samples']>=self.threshold:
            self._save(epoch(self.current['samples'][-1]),False)
        self.current=None
