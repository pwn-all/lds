"""Release-specific bindings on the combined GTK build."""

import pytest

from tests.integration.test_webkit_safari_apis import needs, page, url  # noqa: F401

pytestmark = pytest.mark.usefixtures("webkit_engine")


def profile(modern):
    return {
        "safari27" if modern else "safari272": "mac" if modern else "ios",
        "safari_platform": "mac" if modern else "iphone",
        "webgpu": True,
        "touch_events": not modern,
        "web_page_namespace": not modern,
    }


@pytest.mark.parametrize("modern", [True, False])
def test_graphics_and_window(url, modern):  # noqa: F811
    needs("safari27", "0160")
    values = page(
        url,
        """
        const own = (c, k) => Object.hasOwn(c.prototype, k);
        const errors = [GPUValidationError, GPUOutOfMemoryError, GPUInternalError];
        return JSON.stringify({
            errors: errors.map(c => [Object.getPrototypeOf(c).name || '',
                Object.getPrototypeOf(c.prototype).constructor.name, own(c, 'message'), new c('x').message]),
            texture: own(GPUTexture, 'textureBindingViewDimension'),
            groups: ['Min','Max'].map(s => own(GPUAdapterInfo, 'subgroup'+s+'Size')),
            colors: [WebGLRenderingContext, WebGL2RenderingContext].map(c =>
                typeof Object.getOwnPropertyDescriptor(c.prototype, 'drawingBufferColorSpace')?.set),
            angle: new PointerEvent('pointerdown', {azimuthAngle: 0.5}).azimuthAngle,
            notifications: own(ServiceWorkerRegistration, 'showNotification') ||
                own(ServiceWorkerRegistration, 'getNotifications'),
            browser: Object.getOwnPropertyDescriptor(window, 'browser')?.set === undefined
        });
        """,
        device=profile(modern),
    )
    assert values == {
        "errors": [["GPUError" if modern else "", "GPUError" if modern else "Object", not modern, "x"]] * 3,
        "texture": modern,
        "groups": [modern] * 2,
        "colors": ["function"] * 2,
        "angle": 0.5,
        "notifications": modern,
        "browser": True,
    }
