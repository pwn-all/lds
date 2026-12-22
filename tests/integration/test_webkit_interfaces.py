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


@pytest.mark.parametrize("modern", [True, False])
def test_style_and_ranges(url, modern):  # noqa: F811
    values = page(
        url,
        """
        const style = document.body.style;
        style.fitTolerance = '3px';
        const sheet = new CSSStyleSheet();
        sheet.replaceSync('@container card (width > 5px) {}');
        const el = document.body.appendChild(document.createElement('p'));
        el.textContent = 'Sample text';
        const r = new Range();
        r.selectNodeContents(el);
        const h = new Highlight(r);
        CSS.highlights.set('test', h);
        const {x,y} = r.getBoundingClientRect();
        return JSON.stringify([
            style.getPropertyValue('fit-tolerance'), 'hyphenateLimitChars' in style,
            CSS.supports('hyphenate-limit-chars','5'),
            CSS.supports('(width: if(style(--a: 1): 1px; else: 2px))'),
            ...['color-COLRv1','color-CBDT','incremental','features-graphite'].map(t=>CSS.supports('font-tech('+t+')')),
            sheet.cssRules[0].conditions?.[0].name ?? null,
            CSS.highlights.highlightsFromPoint?.(x+1,y+1)[0]?.ranges[0] === r
        ]);
        """,
        device=profile(modern),
    )
    assert values == ["3px", *([modern] * 7), "card" if modern else None, modern]


@pytest.mark.parametrize("modern", [True, False])
def test_navigation_transition(url, modern):  # noqa: F811
    values = page(
        url,
        """
        const order = [];
        navigation.addEventListener('navigate', e => {
            e.intercept({
                async precommitHandler(c) {
                    order.push('before');
                    await Promise.resolve();
                    c.redirect('#second');
                    c.addHandler(() => order.push('added'));
                },
                async handler() {
                    order.push(location.hash);
                    const t = navigation.transition;
                    if (t.committed) {
                        await t.committed;
                        order.push(new URL(t.to.url).hash);
                    }
                }
            });
        }, {once:true});
        await navigation.navigate('#first').finished;
        return JSON.stringify([typeof NavigationPrecommitController, ...order]);
        """,
        device=profile(modern),
    )
    assert values == (["function", "before", "#second", "added", "#second"] if modern else ["undefined", "#first"])
