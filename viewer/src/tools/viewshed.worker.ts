import {
  computeViewshedBitmap,
  type ViewshedComputeInput,
  type ViewshedComputeOutput,
} from './viewshed_core';

self.onmessage = (event: MessageEvent<ViewshedComputeInput>) => {
  const result: ViewshedComputeOutput = computeViewshedBitmap(event.data);
  const transferable: Transferable[] = [result.rgba.buffer];
  (self as unknown as { postMessage: (msg: ViewshedComputeOutput, transfer: Transferable[]) => void }).postMessage(
    result,
    transferable,
  );
};
