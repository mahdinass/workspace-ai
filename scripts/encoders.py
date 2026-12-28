"""CPU-only ONNX inference for retrieval; no generation or model downloads."""
import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer
from models import verify
from hindsight_api.engine.embeddings import Embeddings
from hindsight_api.engine.cross_encoder import CrossEncoderModel


class Encoder:
    provider_name="onnx"
    def __init__(self):
        self.session=None
        self.count=0

    async def initialize(self):
        if self.session is not None:
            return
        path=verify(self.kind)
        self.tokenizer=Tokenizer.from_file(str(path/"tokenizer.json"))
        self.tokenizer.enable_padding()
        self.tokenizer.enable_truncation(max_length=256 if self.kind=="embed" else 512)
        opts=ort.SessionOptions()
        opts.intra_op_num_threads=2
        opts.inter_op_num_threads=1
        self.session=ort.InferenceSession(str(path/"model_quantized.onnx"),
                                         opts,providers=["CPUExecutionProvider"])

    def batches(self, rows):
        for i in range(0,len(rows),8):
            tokens=self.tokenizer.encode_batch(list(rows[i:i+8]))
            feed={key:np.asarray([getattr(t,attr) for t in tokens],dtype=np.int64)
                  for key,attr in (("input_ids","ids"),("attention_mask","attention_mask"),
                                   ("token_type_ids","type_ids"))}
            inputs={k.name:feed[k.name] for k in self.session.get_inputs()}
            self.count+=len(tokens)
            yield self.session.run(None,inputs)[0],feed["attention_mask"]


class Semantic(Encoder,Embeddings):
    kind="embed"
    dimension=384
    model_name="all-MiniLM-L6-v2"
    async def encode(self,texts,**kwargs):
        await self.initialize()
        output=[]
        for tensor,mask in self.batches(texts):
            pooled=(tensor*mask[:,:,None]).sum(1)/mask.sum(1,keepdims=True)
            output.extend((pooled/np.maximum(np.linalg.norm(pooled,axis=1,keepdims=True),1e-9)).tolist())
        return output


class Rerank(Encoder,CrossEncoderModel):
    kind="rank"
    async def _predict(self,pairs):
        await self.initialize()
        return [float(x) for scores,_ in self.batches(pairs) for x in scores.flatten()]
