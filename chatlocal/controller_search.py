"""Bounded official search transports; keys never inherit the model key."""
import ipaddress,json,socket,urllib.error,urllib.request
from urllib.parse import urlparse

def validate_base(value):
    value=value.rstrip('/')
    if value=='https://api.tavily.com':return value
    if value in ('https://api.deepseek.com','https://api.deepseek.com/v1',
                 'https://api.deepseek.com/v1/tools','https://api.deepseek.com/v1/tools/search'):
        return 'https://api.deepseek.com/v1/tools'
    if value in ('https://open.bigmodel.cn','https://open.bigmodel.cn/api/paas/v4',
                 'https://open.bigmodel.cn/api/paas/v4/web_search'):
        return 'https://open.bigmodel.cn/api/paas/v4/web_search'
    raise ValueError('搜索支持 https://api.tavily.com、https://api.deepseek.com/v1/tools 或 https://open.bigmodel.cn/api/paas/v4/web_search；请另填对应服务的搜索密钥。')

class Tavily:
    service_base='https://api.tavily.com'
    def __init__(self,settings,limits,http=None):
        self.base=validate_base(settings['SEARCH_BASE']);self.key=settings.get('SEARCH_API_KEY','');self.s=dict(limits)
        if self.base!=self.service_base:raise ValueError('搜索适配器与服务地址不匹配。')
        if not self.key:raise ValueError('尚未配置搜索服务密钥。')
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self,*args,**kwargs):return None
        self.http=http or urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    def post(self,path,body):
        request=urllib.request.Request(self.base+path,data=json.dumps(body).encode(),
            headers={'Content-Type':'application/json','Authorization':'Bearer '+self.key},method='POST')
        with self.http.open(request,timeout=self.request_timeout(path)) as response:
            raw=response.read(self.s['max_response_bytes']+1)
        if len(raw)>self.s['max_response_bytes']:raise ValueError('response_too_large')
        value=json.loads(raw)
        if not isinstance(value,dict):raise ValueError('invalid_response')
        return value
    def request_timeout(self,path):
        return min(20,self.s['timeout_seconds'])
    @staticmethod
    def error(exc):
        if isinstance(exc,urllib.error.HTTPError):return 'http_'+str(exc.code)
        if isinstance(exc,(TimeoutError,socket.timeout)) or isinstance(getattr(exc,'reason',None),(TimeoutError,socket.timeout)):return 'timeout'
        return 'search_failed'
    def search(self,query):
        try:
            data=self.post('/search',dict(query=query,max_results=min(5,self.s['count']),search_depth='basic',include_answer=False,include_raw_content=False))
            items=[]
            for row in (data.get('results') or [])[:min(5,self.s['count'])]:
                if not isinstance(row,dict):continue
                url=str(row.get('url') or '');parsed=urlparse(url)
                if parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password or parsed.port not in (None,443) or len(url)>500:continue
                try:
                    if not ipaddress.ip_address(parsed.hostname).is_global:continue
                except ValueError:
                    if '.' not in parsed.hostname or parsed.hostname.lower().endswith(('.localhost','.local','.internal')):continue
                items.append(dict(url=url,title=str(row.get('title') or '')[:200],summary=str(row.get('content') or '')[:self.s['max_summary_chars']],date=str(row.get('published_date') or '')[:60]))
            return dict(ok=bool(items),results=items,error='' if items else 'no_results')
        except (OSError,ValueError,TypeError,KeyError,RuntimeError) as exc:return dict(ok=False,results=[],error=self.error(exc))
    def fetch(self,url):
        try:
            data=self.post('/extract',dict(urls=[url],extract_depth='basic',format='text',include_images=False))
            row=next((x for x in data.get('results',[]) if isinstance(x,dict) and x.get('url')==url),{})
            content=str(row.get('raw_content') or '')[:self.s['max_content_chars']]
            return dict(ok=bool(content),content=content,title='',error='' if content else 'empty')
        except (OSError,ValueError,TypeError,KeyError,RuntimeError) as exc:return dict(ok=False,content='',title='',error=self.error(exc))

class DeepSeek(Tavily):
    service_base='https://api.deepseek.com/v1/tools'
    def request_timeout(self,path):
        return 30 if path=='/fetch' else super().request_timeout(path)
    def search(self,query):
        if not isinstance(query,str) or not query.strip() or len(query)>128:
            return dict(ok=False,results=[],error='invalid_query_length')
        try:
            data=self.post('/search',dict(query=query,count=min(5,self.s['count']),need_content=False))
            items=[]
            for row in (data.get('results') or [])[:min(5,self.s['count'])]:
                if not isinstance(row,dict):continue
                url=str(row.get('url') or '');parsed=urlparse(url)
                if parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password or parsed.port not in (None,443) or len(url)>500:continue
                try:
                    if not ipaddress.ip_address(parsed.hostname).is_global:continue
                except ValueError:
                    if '.' not in parsed.hostname or parsed.hostname.lower().endswith(('.localhost','.local','.internal')):continue
                items.append(dict(url=url,title=str(row.get('title') or '')[:200],
                    summary=str(row.get('summary') or row.get('snippet') or '')[:self.s['max_summary_chars']],date=str(row.get('date') or '')[:60]))
            return dict(ok=bool(items),results=items,error='' if items else 'no_results')
        except (OSError,ValueError,TypeError,KeyError,RuntimeError) as exc:return dict(ok=False,results=[],error=self.error(exc))
    def fetch(self,url):
        try:
            data=self.post('/fetch',dict(url=url))
            content=str(data.get('content') or '')[:self.s['max_content_chars']]
            return dict(ok=bool(content),content=content,title=str(data.get('title') or '')[:200],error='' if content else 'empty')
        except (OSError,ValueError,TypeError,KeyError,RuntimeError) as exc:return dict(ok=False,content='',title='',error=self.error(exc))

class Zhipu(Tavily):
    service_base='https://open.bigmodel.cn/api/paas/v4/web_search'
    engine='search_std'
    def search(self,query):
        if not isinstance(query,str) or not query.strip() or len(query)>128:
            return dict(ok=False,results=[],error='invalid_query_length')
        try:
            data=self.post('',dict(search_engine=self.engine,search_query=query,
                count=min(5,self.s['count']),content_size='medium'))
            if isinstance(data.get('error'),dict):
                return dict(ok=False,results=[],error='provider_error')
            items=[]
            for row in (data.get('search_result') or [])[:min(5,self.s['count'])]:
                if not isinstance(row,dict):continue
                url=str(row.get('link') or '');parsed=urlparse(url)
                if parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password or parsed.port not in (None,443) or len(url)>500:continue
                try:
                    if not ipaddress.ip_address(parsed.hostname).is_global:continue
                except ValueError:
                    if '.' not in parsed.hostname or parsed.hostname.lower().endswith(('.localhost','.local','.internal')):continue
                items.append(dict(url=url,title=str(row.get('title') or '')[:200],
                    summary=str(row.get('content') or '')[:self.s['max_summary_chars']],
                    date=str(row.get('publish_date') or '')[:60]))
            return dict(ok=bool(items),results=items,error='' if items else 'no_results')
        except (OSError,ValueError,TypeError,KeyError,RuntimeError) as exc:return dict(ok=False,results=[],error=self.error(exc))
    def fetch(self,url):
        from .web_reader import read_public_page
        return read_public_page(url,self.s)

class DirectWebReader:
    """Direct public URL reader available without a search API key."""
    def __init__(self,limits):
        self.s=dict(limits)
    def fetch(self,url):
        from .web_reader import read_public_page
        return read_public_page(url,self.s)

class SearchBinding:
    def __init__(self,module,limits,runtime,load,protect=None):
        self.module,self.limits,self.runtime,self.load,self.protect=module,limits,runtime,load,protect
    def snapshot(self):
        values=self.load()
        if not values.get('SEARCH_BASE') or not values.get('SEARCH_API_KEY'):return None
        try:
            base=validate_base(values['SEARCH_BASE'])
            provider=(DeepSeek if base==DeepSeek.service_base else
                      Zhipu if base==Zhipu.service_base else Tavily)
            client=provider(values,self.limits)
        except ValueError:return None
        if self.protect:self.protect(client.key)
        return self.module.ManagedSearchClient(client,self.runtime)
    def fetch_snapshot(self):
        return self.module.ManagedSearchClient(
            DirectWebReader(self.limits),
            self.runtime,
            categories=('external_tools',),
        )
