"""Bounded photo OCR queue; heavy inference runs in a disposable subprocess."""
import asyncio
import json
import logging
import os
import re
import sys
import tempfile
import time
from collections import OrderedDict
from pathlib import Path

log = logging.getLogger('promo-ocr')
OCR_CHANNELS = frozenset({'bandurka34', 'magicproverka'})
CODE = re.compile(r'(?<![A-Z0-9])MD-[A-Z0-9]{4}-[A-Z0-9]{4}-[A-Z0-9]{4}(?![A-Z0-9])')

def extract_codes(rows):
    found = {}
    for _, text, confidence in rows or []:
        if float(confidence) < .85:
            continue
        text = str(text).upper().translate(str.maketrans({'–':'-', '—':'-', '−':'-'}))
        text = re.sub(r'\s*-\s*', '-', text)
        for match in CODE.finditer(text):
            code = match.group()
            found[code] = {'code':code, 'confidence':round(float(confidence),3)}
    return list(found.values())

def photos_for_message(message):
    photo = getattr(message, 'photo', None)
    photos = [photo] if photo else []
    for p in getattr(getattr(message, 'rich_message', None), 'photos', []) or []:
        if not any(getattr(x,'id',None)==getattr(p,'id',None) for x in photos):
            photos.append(p)
    return photos

class PhotoPromos:
    def __init__(self, client, destination, seen, save_promo, status):
        self.client,self.destination,self.seen,self.save_promo,self.status=client,destination,seen,save_promo,status
        self.queue=asyncio.Queue(maxsize=20)
        self.accepted=OrderedDict()
        self.status['ocr']='ready'

    def enqueue(self, message, chat_id, username, title):
        if (username or '').lower() not in OCR_CHANNELS:
            return False
        photos=photos_for_message(message)
        if not photos:return False
        key=(chat_id,message.id,tuple(getattr(p,'id',None) for p in photos))
        if key in self.accepted:return False
        try:self.queue.put_nowait((key,photos,chat_id,username,title))
        except asyncio.QueueFull:
            self.status['ocr_last_error']='queue_full'
            log.warning('Photo OCR queue full; post=%s chat=%s',message.id,chat_id)
            return False
        self.accepted[key]=None
        while len(self.accepted)>2000:self.accepted.popitem(last=False)
        self.status['ocr_pending']=self.queue.qsize()
        return True

    async def recognize(self, photo):
        with tempfile.TemporaryDirectory(prefix='halyava-ocr-') as directory:
            path=Path(directory)/'photo.jpg'
            await asyncio.wait_for(self.client.download_media(photo,file=str(path)),30)
            if not path.exists() or path.stat().st_size>12*1024*1024:
                raise ValueError('Image missing or too large')
            env=os.environ.copy()
            env.update(OMP_NUM_THREADS='1',OPENBLAS_NUM_THREADS='1',MKL_NUM_THREADS='1')
            process=await asyncio.create_subprocess_exec(sys.executable,str(Path(__file__).resolve()),str(path),stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE,env=env)
            try:
                output,_=await asyncio.wait_for(process.communicate(),90)
                if process.returncode:raise RuntimeError('OCR subprocess failed')
                result=json.loads(output)
                return [r['code'] for r in result['codes']]
            finally:
                if process.returncode is None:
                    process.kill()
                    await process.communicate()

    async def publish(self,codes,post_id,username,title,chat_id=None):
        new=list(dict.fromkeys(c for c in codes if c not in self.seen))
        if not new:return
        link=f'https://t.me/{username}/{post_id}' if username else (f'https://t.me/c/{str(chat_id).removeprefix("-100")}/{post_id}' if chat_id else '')
        text='✈️ TELEGRAM | MAGIC DROP · '+str(title or username or chat_id)+'\n\n'
        text+='\n'.join('🔑 '+c for c in new)
        text+='\n\n📷 Распознано с картинки. Проверь похожие символы 0/O и 1/I в оригинале.'
        if link:text+='\n📢 Оригинал: '+link
        await self.client.send_message(self.destination,text,parse_mode=None,link_preview=False)
        for code in new:
            self.seen.add(code)
            self.save_promo(code,title or username or str(chat_id),'TELEGRAM',time.strftime('%H:%M:%S'))
        self.status['ocr_codes_sent']=self.status.get('ocr_codes_sent',0)+len(new)

    async def run(self):
        while True:
            key,photos,chat_id,username,title=await self.queue.get()
            self.status['ocr']='processing';start=time.monotonic()
            codes=[]
            try:
                for photo in photos:
                    codes.extend(await self.recognize(photo))
                for attempt in range(3):
                    try:
                        await self.publish(codes,key[1],username,title,chat_id)
                        break
                    except asyncio.CancelledError:raise
                    except Exception:
                        if attempt==2:raise
                        await asyncio.sleep(5)
                self.status['ocr_last_processed_at']=int(time.time())
                self.status['ocr_last_seconds']=round(time.monotonic()-start,1)
                log.info('Photo OCR chat=%s post=%s codes=%s elapsed=%.1fs',chat_id,key[1],len(set(codes)),time.monotonic()-start)
            except asyncio.CancelledError:raise
            except Exception as exc:
                self.accepted.pop(key,None)
                self.status['ocr_last_error']=type(exc).__name__
                log.warning('Photo OCR failed chat=%s post=%s reason=%s',chat_id,key[1],type(exc).__name__)
            finally:
                self.queue.task_done()
                self.status['ocr_pending']=self.queue.qsize()
                self.status['ocr']='ready'

def main():
    # Only the child imports the OCR models and image libraries.
    from PIL import Image
    import numpy as np
    from rapidocr_onnxruntime import RapidOCR
    Image.MAX_IMAGE_PIXELS=20_000_000
    with Image.open(sys.argv[1]) as picture:
        picture=picture.convert('RGB')
        picture.thumbnail((1600,1600))
        pixels=np.array(picture)[:,:,::-1].copy()
    engine=RapidOCR(intra_op_num_threads=1,inter_op_num_threads=1)
    rows,_=engine(pixels)
    result={'codes':extract_codes(rows)}
    if sys.platform!='win32':
        import resource
        result['peak_rss_mb']=round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024,1)
    print(json.dumps(result))

if __name__=='__main__':main()
