"""Safe, stable media diagnostics; never persist remote exception text."""
import re
class MediaError(ValueError):
    def __init__(self, code, stage, causes=()):
        self.code, self.stage, self.causes = code, stage, list(causes)
        super().__init__(code)

def diagnostic(exc, stage='media'):
    if isinstance(exc, MediaError):
        return dict(code=exc.code, stage=exc.stage, causes=exc.causes)
    code=getattr(exc,'code',None)
    if isinstance(code,str) and re.fullmatch('[a-z][a-z0-9_]{0,63}',code):
        return dict(code=code,stage=getattr(exc,'stage',stage),exception_type=type(exc).__name__)
    text=str(exc)
    groups=[('source_expired',('过期','撤回','来源范围')),('binding_not_ready',('QQ绑定','接收已断开','实时接收断开')),
        ('permission_revoked',('授权','权限','取消','停止')),('image_too_large',('MiB','尺寸或动画帧数')),
        ('decode_invalid',('损坏','图片格式','图片为空')),('download_timeout',('超时',)),
        ('download_unavailable',('下载失败','图片地址','公网','DNS')),('local_write_failed',('存储','写入'))]
    code=next((code for code, words in groups if any(w in text for w in words)), 'media_unavailable')
    return dict(code=code,stage=stage,exception_type=type(exc).__name__)
