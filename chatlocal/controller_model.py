"""Per-request model snapshots; changing credentials never owns a QQ receiver."""
from . import model_provider


class ModelBinding:
    def __init__(self, module, config, runtime, load, protect=None):
        self.module,self.config,self.runtime,self.load,self.protect=module,config,runtime,load,protect

    def snapshot(self):
        settings=self.load()
        if not settings.get('MODEL') or not settings.get('API_KEY'):
            raise self.module.ModelFailure('budget_unavailable')
        try:
            connection=model_provider.connection(settings)
        except ValueError as exc:
            # A key deliberately saved for another host is never sent to a new
            # one, even if the address field was edited alone.
            raise self.module.ModelFailure(getattr(exc,'code','model_configuration')) from None
        base=connection['base_url'];name=connection['model']
        config=dict(self.config)
        config['model']=dict(self.config['model'],base_url=base,name=name,
                             provider=connection['provider'])
        client=self.module.DeepSeek(config,budget=self.runtime)
        client.key=connection['key']
        if self.protect:self.protect(connection['key'])
        return client
