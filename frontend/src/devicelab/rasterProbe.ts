// The build's own CPU canvas (render.canvas_cpu, the capture page's recipe) under one --lds-raster-arch: the browser
// manager runs it once per raster class at a build's registration (lds.runtime.browser.gpu.raster_probe), so a Device
// Lab profile draws with the class whose output is the device capture's.
import { canvasCpu } from '../../../capture/src/core/collect/render'

void canvasCpu().then(
  (r) => console.log('LDS-RASTER-PROBE' + JSON.stringify(r)),
  (e: unknown) => console.log('LDS-RASTER-PROBE' + JSON.stringify({ error: String(e) })),
)
