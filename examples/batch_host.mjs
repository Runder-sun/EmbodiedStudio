// Use as createStudio({ remote: batchRemote(peakByProject) }) for measured workloads.
import { executeRemote } from '../src/remote.mjs';

export function batchRemote(peakByProject, execute = executeRemote) {
  return (payload, options = {}) => {
    const peak = peakByProject.get(payload.projectId);
    return execute(payload, peak === undefined ? options : { executionGpuPeakMiB: peak, ...options });
  };
}
