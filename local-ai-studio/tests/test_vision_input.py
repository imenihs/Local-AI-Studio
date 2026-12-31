# -*- coding: utf-8 -*-
"""画像をモデルへ渡す直前の大きさ合わせ（AC-01）。"""
import base64
import io
import unittest
from types import SimpleNamespace

from PIL import Image

from studio import vision_input as V
from studio.engine import install
from studio.schemas import Policy


def picture(width, height, kind='PNG'):
    out = io.BytesIO()
    Image.new('RGB', (width, height), 'white').save(out, kind)
    return base64.b64encode(out.getvalue()).decode()


def size_of(encoded):
    with Image.open(io.BytesIO(base64.b64decode(encoded))) as image:
        return image.size


class VisionInputTest(unittest.TestCase):
    def test_small_images_reach_the_minimum_and_keep_the_shape(self):
        for size in ((320, 240), (1024, 768), (1024, 1024), (240, 900)):
            width, height = size_of(V.enlarge(picture(*size),
                                              V.QWEN_MIN_TOKENS))
            self.assertGreaterEqual(width * height,
                                    V.QWEN_MIN_TOKENS * V.PIXELS_PER_TOKEN)
            self.assertAlmostEqual(width / height, size[0] / size[1], delta=.01)

    def test_large_and_unreadable_images_are_not_touched(self):
        large = picture(2048, 1536)
        self.assertIs(V.enlarge(large, V.QWEN_MIN_TOKENS), large)
        broken = base64.b64encode(b'not an image').decode()
        for bad in (broken, '***'):
            self.assertEqual(V.enlarge(bad, V.QWEN_MIN_TOKENS), bad)
            self.assertEqual(V.image_tokens(bad, V.QWEN_MIN_TOKENS),
                             V.DEFAULT_TOKENS)

    def test_a_thin_image_does_not_grow_without_limit(self):
        width, height = size_of(V.enlarge(picture(2000, 20),
                                          V.QWEN_MIN_TOKENS))
        self.assertEqual(width, V.MAX_SIDE)
        self.assertLess(height, 60)

    def test_only_qwen_gets_the_copy_and_the_original_stays(self):
        image = picture(640, 480)
        messages = [{'role': 'system', 'content': 'x'},
                    {'role': 'user', 'content': 'y', 'images': [image]}]
        self.assertIs(V.for_model(messages, 'gemma4:12b'), messages)
        sent = V.for_model(messages, 'qwen3.5:9b')
        self.assertNotEqual(sent[1]['images'], [image])
        self.assertEqual(messages[1]['images'], [image])
        self.assertIs(sent[0], messages[0])

    def test_large_images_are_counted_by_their_size(self):
        def cost(size, tag):
            return V.images_cost([{'images': [picture(*size)]}], tag)
        self.assertEqual(cost((2048, 2048), 'qwen3.5:9b'), 4096)
        self.assertEqual(cost((640, 480), 'qwen3.5:9b'), V.DEFAULT_TOKENS)
        self.assertEqual(cost((2048, 2048), 'gemma4:12b'), V.DEFAULT_TOKENS)
        self.assertEqual(V.images_cost([{'content': 'x'}], 'qwen3.5:9b'), 0)


class SentToTheModelTest(unittest.IsolatedAsyncioTestCase):
    async def test_the_enlarged_copy_is_what_the_model_gets(self):
        app = SimpleNamespace(get=lambda *a, **k: (lambda f: f))
        S = SimpleNamespace(app=app, CONFIG={
            'models': {'qwen': 'qwen3.5:9b', 'gemma': 'gemma4:12b'},
            'thinking_models': [], 'max_context': 32768, 'num_ctx': 4096})
        install(S)
        S.MODELS = S.CONFIG['models']

        # 載っている大きさは、実物の Ollama へ聞きに行かせない。
        async def not_loaded(h, model, tag):
            return None
        S.SERVERS.loaded_context = not_loaded
        seen = {}

        async def infer(h, model, messages, stream=False, **extra):
            seen[model] = messages
            yield {'message': {'content': 'はい'}, 'done': True,
                   'done_reason': 'stop'}
        S.infer = infer
        image = picture(1024, 768)
        for model in ('qwen', 'gemma'):
            async for _ in S.checked(None, model, [
                    {'role': 'user', 'content': 'x', 'images': [image]}],
                    'answer', Policy()):
                pass
        self.assertGreater(size_of(seen['qwen'][0]['images'][0])[0], 1024)
        self.assertEqual(seen['gemma'][0]['images'], [image])
        plan = S.policy_for('qwen', [{'role': 'user', 'content': 'x',
                                      'images': [picture(2048, 2048)]}])
        self.assertEqual(plan['breakdown']['images'], 4096)


if __name__ == '__main__':
    unittest.main()
