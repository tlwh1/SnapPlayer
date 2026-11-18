import json, statistics, subprocess, threading, time
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'apps' / 'substream-studio'))

from config import AppSettings
from core.domain.models import AsrSegment, PipelineOptions
from core.infra.translation.llama_cpp_adapter import infer_gguf_filename
from core.infra.translation.prompt_utils import build_asr_line_hints
from core.runtime_env import get_gpu_status
from core.service.translation_helper import translate_chunk_with_cache
import psutil
import server

OUT = Path(__file__).resolve().parent
CORPUS = json.loads((OUT / 'benchmark-corpus.json').read_text(encoding='utf-8'))
MODELS = [
    ('4B', 'mradermacher/translategemma-4b-it-GGUF'),
    ('12B', 'unsloth/gemma-3-12b-it-GGUF'),
]
REPEATS = 3

class NoCache:
    def get(self, *args): return None
    def put(self, *args): pass

class Sampler:
    def __init__(self):
        self.proc = psutil.Process()
        self.lock = threading.Lock()
        self.running = True
        self.phase = 'startup'
        self.rows = {}
        self.thread = threading.Thread(target=self._loop, daemon=True)
    def start(self): self.thread.start()
    def set_phase(self, name):
        with self.lock: self.phase = name
    def _loop(self):
        while self.running:
            try:
                proc_mb = self.proc.memory_info().rss / (1024*1024)
                for child in self.proc.children(recursive=True):
                    try: proc_mb += child.memory_info().rss / (1024*1024)
                    except (psutil.Error, OSError): pass
                row = subprocess.run(['nvidia-smi','--query-gpu=memory.used,utilization.gpu','--format=csv,noheader,nounits'],capture_output=True,text=True,timeout=2,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                fields = row.stdout.strip().split(',')
                gpu_mb, gpu_util = int(fields[0].strip()), int(fields[1].strip())
                with self.lock:
                    entry = self.rows.setdefault(self.phase, {'peak_process_tree_rss_mb':0,'peak_gpu_used_mb':0,'peak_gpu_util_percent':0,'samples':0})
                    entry['peak_process_tree_rss_mb'] = round(max(entry['peak_process_tree_rss_mb'],proc_mb),1)
                    entry['peak_gpu_used_mb'] = max(entry['peak_gpu_used_mb'],gpu_mb)
                    entry['peak_gpu_util_percent'] = max(entry['peak_gpu_util_percent'],gpu_util)
                    entry['samples'] += 1
            except Exception:
                pass
            time.sleep(.45)
    def close(self):
        self.running=False
        self.thread.join(timeout=3)
    def snapshot(self):
        with self.lock: return json.loads(json.dumps(self.rows))

def make_segments(language, items):
    return [AsrSegment(index=i+1,start_sec=i*3.3,end_sec=i*3.3+max(1.4,min(4.8,len(item['source'])*0.17)),text=item['source'],language=language,speaker=('S1' if i%2==0 else 'S2'),speaker_gender=('female' if i%2==0 else 'male')) for i,item in enumerate(items)]

def main():
    app=server
    gpu=get_gpu_status(refresh=True)
    if not gpu.cuda_available:
        raise RuntimeError(f'CUDA unavailable: {gpu}')
    baseline={'device_name':gpu.device_name,'total_vram_mb':gpu.total_vram_mb,'baseline_used_vram_mb':gpu.used_vram_mb,'cuda_available':gpu.cuda_available}
    results={'date':'2026-11-16','method':'Production translation helper + shared TranslatorRegistry; same CUDA settings, 4-line GGUF groups, 3 repeats per language (Japanese and English), use_translation_cache=False, no reflection. Models run sequentially and the prior local model is unloaded by the shared scheduler.','repeats_per_language':REPEATS,'corpus':{'Japanese':len(CORPUS['ja']['items']),'English':len(CORPUS['en']['items'])},'hardware':baseline,'models':{}}
    registry=app.shared_translator_registry
    cache=NoCache()
    for label, model_id in MODELS:
        print(f'[{label}] creating translator',flush=True)
        options=PipelineOptions(video_path=OUT/'synthetic-no-media.mp4',translator_backend='llm_local',translator_model=model_id,device='cuda',source_lang='ja',target_lang='ko',use_translation_cache=False,max_line_chars=22)
        translator=registry.get_translator(options)
        adapter=translator.delegate
        sampler=Sampler(); sampler.start()
        load_started=time.perf_counter(); translator.warmup(); load_sec=time.perf_counter()-load_started
        sampler.set_phase('inference')
        outputs={}; timings={'ja':[],'en':[]}; cue_ready={'ja':[],'en':[]}
        for language in ['ja','en']:
            pack=CORPUS[language]
            segments=make_segments(language,pack['items'])
            hints=build_asr_line_hints(segments,target_lang='ko')
            for repeat in range(REPEATS):
                ready=[]; started=time.perf_counter()
                result=translate_chunk_with_cache(segments,translator,cache,source_lang=language,target_lang='ko',model_cache_key=f'benchmark:{model_id}',use_cache=False,context_before=pack['context'],max_line_chars=22,glossary=pack['glossary'],reflection_pass=False,on_partial_translated=lambda subs: ready.extend((time.perf_counter()-started,s.index) for s in subs))
                elapsed=time.perf_counter()-started
                timings[language].append(round(elapsed,3))
                cue_ready[language].append(round(min((t for t,_ in ready),default=elapsed),3))
                if repeat==0:
                    outputs[language]=[{'index':i+1,'source':pack['items'][i]['source'],'reference':pack['items'][i]['reference'],'criteria':pack['items'][i]['criteria'],'translation':s.translated_text} for i,s in enumerate(result)]
                print(f'[{label}] {language} run {repeat+1}/{REPEATS}: {elapsed:.2f}s, {len(result)} cues',flush=True)
        adapter_details={'parallel_groups':adapter._active_parallel_groups,'context_per_slot':adapter._active_ctx_per_slot,'fit_target_mb':adapter._active_fit_target_mb,'gpu_layers':adapter._active_gpu_layers,'hybrid_offload':adapter._active_hybrid_mode}
        samples=sampler.snapshot(); sampler.close()
        summary={}
        total_cues=0; total_sec=0.0
        for language, runs in timings.items():
            flat=sorted(runs)
            med=statistics.median(flat); total_sec+=sum(runs); total_cues+=len(CORPUS[language]['items'])*REPEATS
            summary[language]={'runs_sec':runs,'median_sec':round(med,3),'cues_per_sec':round(len(CORPUS[language]['items'])/med,3),'median_first_cue_sec':statistics.median(cue_ready[language])}
        results['models'][label]={'model_id':model_id,'filename':infer_gguf_filename(model_id),'gguf_bytes':next((p.stat().st_size for p in Path(app.settings.models_cache_dir).resolve().rglob(infer_gguf_filename(model_id))),None),'model_server_startup_sec':round(load_sec,3),'production_runtime_profile':adapter_details,'timings':summary,'aggregate_cues_per_sec':round(total_cues/total_sec,3),'sampled_resource_peaks':samples,'outputs_first_run':outputs}
        print(f'[{label}] startup {load_sec:.1f}s, throughput {results["models"][label]["aggregate_cues_per_sec"]:.2f} cues/s',flush=True)
        translator.unload()
    a,b=results['models']['4B'],results['models']['12B']
    results['comparison']={'overall_speed_ratio_4b_vs_12b':round(a['aggregate_cues_per_sec']/b['aggregate_cues_per_sec'],3),'startup_ratio_12b_over_4b':round(b['model_server_startup_sec']/a['model_server_startup_sec'],3),'notes':['Latency is measured after llama-server startup; startup time is reported separately.','GPU memory is sampled globally with nvidia-smi and can include desktop processes.','Three repeats per language give an indicative local result, not a broad model-quality benchmark.']}
    (OUT/'benchmark-results.json').write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'comparison':results['comparison'],'resource_peaks':{k:v['sampled_resource_peaks'] for k,v in results['models'].items()}},ensure_ascii=False,indent=2),flush=True)

if __name__=='__main__': main()
