"""Build a self-contained browser audio review using the supplied player's synthesis code."""
import argparse
import json
import re
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

PAGE = r'''<!doctype html><meta charset="utf-8"><title>Wave Player audio review</title>
<style>body{font:16px system-ui;max-width:1100px;margin:30px auto;background:#f5f6fa;color:#18202b}button,select{padding:10px;margin:5px}table{border-collapse:collapse;width:100%;background:white}td,th{padding:8px;border:1px solid #ccd2dc;text-align:right}td:first-child{text-align:left}pre{white-space:pre-wrap}h1{font-size:24px}</style>
<h1>Wave Player · Seq별 음량 검토</h1>
<p>단위: dBFS. 실제 스피커 SPL이나 LUFS가 아닙니다. Active RMS는 100ms 구간 중 RMS가 -70dBFS 이상인 구간만 계산합니다. 드문 타격은 전체 RMS가 낮아도 정상입니다.</p>
<button id="analyze">전체 분석</button><select id="solo"></select><button id="play">선택 Seq 재생</button><button id="mix">전체 믹스 재생</button><button id="stop">정지</button>
<p id="status">분석 전</p><table><thead><tr><th>Seq</th><th>Peak</th><th>전체 RMS</th><th>Active RMS</th><th>샘플 수</th></tr></thead><tbody id="rows"></tbody></table><pre id="result"></pre>
<script>
__ENGINE__
const scores=__SCORES__;
const cache=[],metrics=[];let mixed=null,context=null,playing=null;
const db=x=>x>0?20*Math.log10(x):null;
function measure(pcm){let peak=0,sum=0,activeSum=0,activeCount=0;
 for(let i=0;i<pcm.length;i+=4410){let energy=0,end=Math.min(i+4410,pcm.length);for(let j=i;j<end;j++){const x=pcm[j];if(!Number.isFinite(x))throw Error('Nonfinite audio');peak=Math.max(peak,Math.abs(x));energy+=x*x}sum+=energy;if(Math.sqrt(energy/(end-i))>=Math.pow(10,-70/20)){activeSum+=energy;activeCount+=end-i}}
 return {peak_dbfs:db(peak),rms_dbfs:db(Math.sqrt(sum/pcm.length)),active_rms_dbfs:activeCount?db(Math.sqrt(activeSum/activeCount)):null,samples:pcm.length};}
const fmt=x=>x===null?'무음':x.toFixed(2);
document.querySelector('#solo').replaceChildren(...scores.map((s,i)=>new Option(`${i+1}. ${s.name}`,i)));
document.querySelector('#analyze').onclick=async()=>{try{
 document.querySelector('#analyze').disabled=true;metrics.length=0;cache.length=0;document.querySelector('#rows').innerHTML='';
 for(let i=0;i<scores.length;i++){
  document.querySelector('#status').textContent=`분석 중 ${i+1}/${scores.length}: ${scores[i].name}`;
  await new Promise(requestAnimationFrame);
  const pcm=Float32Array.from(reviewMusicMaker.createMusic(scores[i].score).sound);
  cache.push(pcm);metrics.push({seq:i+1,name:scores[i].name,...measure(pcm)});
  const m=metrics[i],row=document.querySelector('#rows').insertRow();
  for(const value of [`${i+1}. ${scores[i].name}`,fmt(m.peak_dbfs),fmt(m.rms_dbfs),fmt(m.active_rms_dbfs),m.samples]){
   row.insertCell().textContent=value;
  }
  reviewMusicMaker.clearCache();
 }
 mixed=new Float32Array(Math.max(...cache.map(p=>p.length)));
 for(const pcm of cache)for(let j=0;j<pcm.length;j++)mixed[j]+=pcm[j];
 const rawMix=measure(mixed);const attenuation=Math.max(0,rawMix.peak_dbfs||0);
 if(attenuation)for(let j=0;j<mixed.length;j++)mixed[j]*=Math.pow(10,-attenuation/20);
 const report={sequences:metrics,raw_mix:rawMix,normalized_mix:measure(mixed),mix_attenuation_db:attenuation,normalization:'Seq and mix match SequencerList.makeSound; no per-Seq equal loudness normalization',listening_completed:false};
 document.querySelector('#result').textContent=JSON.stringify(report,null,2);
 document.querySelector('#status').textContent=`분석 완료: ${scores.length} Seq · 합산 전 피크 ${fmt(rawMix.peak_dbfs)} dBFS · 믹스 감쇠 ${attenuation.toFixed(2)} dB. 솔로와 전체 믹스를 비교해 검토하세요.`;
 await fetch('/report',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(report)});
 }catch(e){document.querySelector('#status').textContent='분석 실패: '+e.message}finally{document.querySelector('#analyze').disabled=false}};
function stop(){if(playing){try{playing.stop()}catch{}playing=null}}
async function play(pcm){if(!pcm){document.querySelector('#status').textContent='먼저 전체 분석을 실행하세요';return}stop();context ||= new AudioContext();await context.resume();const b=context.createBuffer(1,pcm.length,44100);b.copyToChannel(pcm,0);playing=context.createBufferSource();playing.buffer=b;const gain=context.createGain();gain.gain.value=0.25;playing.connect(gain).connect(context.destination);playing.start();document.querySelector('#status').textContent='재생 중 (모니터 볼륨 25%)';}
document.querySelector('#play').onclick=()=>play(cache[+document.querySelector('#solo').value]);
document.querySelector('#mix').onclick=()=>play(mixed);document.querySelector('#stop').onclick=()=>{stop();document.querySelector('#status').textContent='재생 정지'};
</script>'''

def make_page(player, score):
    html = player.read_text(encoding='utf8')
    scripts = re.findall(r'<script\b[^>]*>([\s\S]*?)</script>', html, flags=re.IGNORECASE)
    engine_scripts = []
    for script in scripts:
        engine_scripts.append(script)
        if re.search(r'MusicMaker\.createMusic\s*=', script):
            break
    else:
        raise ValueError('The supplied HTML does not expose the expected ROKAF Wave Player parser.')
    # The player initializes Sound.context at load time. Audio review uses the
    # parser's PCM directly and creates a real context on the play button.
    engine = ('const reviewMusicMaker = ((AudioContext) => {\n' + '\n'.join(engine_scripts) +
              '\nSound.fromPcm = pcm => pcm;\nreturn MusicMaker;\n})(class {});')
    lines = score.splitlines()
    header, parts = [], []
    for line in lines:
        if line.startswith('-'):
            parts.append([line])
        elif parts:
            parts[-1].append(line)
        else:
            header.append(line)
    if not parts:
        raise ValueError('No Seq headings in score')
    scores = []
    for i, part in enumerate(parts, 1):
        name = next((l[1:].strip().split('|')[0].strip() for l in part[1:] if l.startswith('$')), f'Seq {i}')
        scores.append({'name': name, 'score': '\n'.join(header + part)})
    return PAGE.replace('__ENGINE__', engine).replace('__SCORES__', json.dumps(scores, ensure_ascii=False).replace('</', '<\\/'))

def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--player', required=True, type=Path)
    cli.add_argument('--score', required=True, type=Path)
    cli.add_argument('-o', '--output', required=True, type=Path)
    cli.add_argument('--serve', action='store_true')
    cli.add_argument('--port', type=int, default=8768)
    args = cli.parse_args()
    page = make_page(args.player, args.score.read_text(encoding='utf8'))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(page, encoding='utf8')
    if not args.serve:
        return
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path not in ('/', '/review.html'):
                self.send_error(404); return
            self.send_response(200); self.send_header('Content-Type', 'text/html; charset=utf-8'); self.end_headers(); self.wfile.write(page.encode('utf8'))
        def do_POST(self):
            if self.path != '/report':
                self.send_error(404); return
            size = int(self.headers.get('Content-Length', '0'))
            if size > 1000000:
                self.send_error(413); return
            report = json.loads(self.rfile.read(size))
            args.output.with_suffix('.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')
            self.send_response(200); self.end_headers(); self.wfile.write(b'OK')
    print(f'Audio review: http://127.0.0.1:{args.port}/review.html', flush=True)
    HTTPServer(('127.0.0.1', args.port), Handler).serve_forever()

if __name__ == '__main__':
    main()
