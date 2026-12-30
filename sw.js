// Cache only this reader's public shell and material served under its own path.
const scope=new URL(self.registration.scope)
const prefix='yanyu-public-'+scope.pathname+'-'
const name=prefix+'cab57e0776c258af'
self.addEventListener('install',event=>event.waitUntil((async()=>{
  const cache=await caches.open(name)
  await cache.add(new Request(new URL('./',scope),{cache:'reload'}))
  await self.skipWaiting()
})()))
self.addEventListener('activate',event=>event.waitUntil((async()=>{
  for(const k of await caches.keys())if(k.startsWith(prefix)&&k!==name)await caches.delete(k)
  await self.clients.claim()
})()))
self.addEventListener('message',event=>{
  if(event.data!=='save-index')return
  event.waitUntil(saveIndex())
})
async function saveIndex(){
  // A single-paper visit never asks for this. Only cache an index already read.
  // Save that public metadata for a later offline search, not the full corpus.
  const cache=await caches.open(name)
  await Promise.allSettled(['catalog.json','cloud.json'].map(async path=>{
    const url=new URL(path,scope)
    if(await cache.match(url))return
    await cache.add(new Request(url,{cache:'force-cache',credentials:'omit',signal:AbortSignal.timeout(20000)}))
  }))
}
self.addEventListener('fetch',event=>{
  const req=event.request,url=new URL(req.url)
  if(req.method!=='GET'||url.origin!==scope.origin||!url.pathname.startsWith(scope.pathname))return
  const path=url.pathname.slice(scope.pathname.length)
  const shell=path===''||path==='index.html'
  const media=/^media\/[a-f0-9]{64}\.(webp|bin)$/.test(path)
  const card=/^cards\/w[a-f0-9]{24}\.json$/.test(path)
  const section=/^sections\/[a-f0-9]{64}\.json$/.test(path)
  if(!shell&&!media&&!card&&!section&&!/^(catalog\.json|cloud\.json|texts\/[a-f0-9]{64}\.json|archive\/[a-f0-9]{64}\.pdf|icon-(192|512)\.png|manifest\.webmanifest|publications\/PMC\d+\.1\.pdf)$/.test(path))return
  if(req.headers.has('Range')||req.headers.has('X-Yanyu-Preview'))return
  // Send the stream to the reader immediately. Cache a second branch in
  // parallel so large files can report progress while still in transit.
  const delivery=(async()=>{
    const cache=await caches.open(name)
    const key=shell?scope.href:url.href
    if(media||section){
      const hit=await cache.match(key)
      if(hit)return {response:hit}
    }
    try{
      const result=await fetch(req,{cache:'no-cache'})
      if(result.ok)return {response:result,saving:cache.put(key,result.clone()).catch(()=>{})}
      return {response:await cache.match(key)||result}
    }catch{
      return {response:await cache.match(key)||Response.error()}
    }
  })()
  event.waitUntil(delivery.then(item=>item.saving))
  event.respondWith(delivery.then(item=>item.response))
})
