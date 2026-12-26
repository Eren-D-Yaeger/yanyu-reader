// Cache only this reader's public shell and material served under its own path.
const scope=new URL(self.registration.scope)
const prefix='yanyu-public-'+scope.pathname+'-'
const name=prefix+'a1b87d6d06e6d807'
self.addEventListener('install',event=>event.waitUntil((async()=>{
  const cache=await caches.open(name)
  await cache.add(new Request(new URL('./',scope),{cache:'reload'}))
  await self.skipWaiting()
})()))
self.addEventListener('activate',event=>event.waitUntil((async()=>{
  for(const k of await caches.keys())if(k.startsWith(prefix)&&k!==name)await caches.delete(k)
  await self.clients.claim()
})()))
self.addEventListener('fetch',event=>{
  const req=event.request,url=new URL(req.url)
  if(req.method!=='GET'||url.origin!==scope.origin||!url.pathname.startsWith(scope.pathname))return
  const path=url.pathname.slice(scope.pathname.length)
  const shell=path===''||path==='index.html'
  if(!shell&&!/^(catalog\.json|cloud\.json|texts\/[a-f0-9]{64}\.json|archive\/[a-f0-9]{64}\.pdf|icon-(192|512)\.png|manifest\.webmanifest|publications\/PMC\d+\.1\.pdf)$/.test(path))return
  if(req.headers.has('Range'))return
  event.respondWith((async()=>{
    const cache=await caches.open(name)
    const key=shell?scope.href:url.href
    try{
      const result=await fetch(req,{cache:'no-cache'})
      if(result.ok){
        try{await cache.put(key,result.clone())}catch{}
        return result
      }
      return await cache.match(key)||result
    }catch{
      return await cache.match(key)||Response.error()
    }
  })())
})
