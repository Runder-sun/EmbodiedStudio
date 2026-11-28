"""Standard and source-indexed RGB access from an open HDF5 demo; stop is exclusive."""
import operator


def _source_slice(demo, key, start, stop):
    import numpy as np
    frames = demo['frame_sources'][key]
    indices = demo['frame_indices'][key][start:stop]
    if (indices.dtype.kind not in 'iu' or indices.shape != (stop-start,)
            or int(indices[0]) < 0 or int(indices[-1]) >= len(frames)
            or np.any(indices[1:] < indices[:-1]) or np.any(indices[1:]-indices[:-1] > 1)):
        raise ValueError('invalid source-frame window index')
    lo, hi = int(indices[0]), int(indices[-1])
    return frames[lo:hi+1], (indices-lo).astype(np.intp)


def read_frame_window(demo, key, start, stop):
    start, stop = operator.index(start), operator.index(stop)
    length = len(demo['obs'][key])
    if not 0 <= start <= stop <= length:
        raise ValueError('window outside episode')
    if 'frame_sources' not in demo or key not in demo['frame_sources']:
        return demo['obs'][key][start:stop], demo['next_obs'][key][start:stop]
    if start == stop:
        return demo['frame_sources'][key][:0], demo['frame_sources'][key][:0]
    pixels, local = _source_slice(demo,key,start,stop+1)
    return pixels[local[:-1]], pixels[local[1:]]


class _ImageSlice:
    """Accelerate only ordinary contiguous slices used by robomimic."""
    def __init__(self, dataset, demo, key, offset):
        self.dataset, self.demo, self.key, self.offset = dataset, demo, key, offset

    def __len__(self):
        return len(self.dataset)

    def __getattr__(self, name):
        return getattr(self.dataset,name)

    def __getitem__(self, selection):
        if isinstance(selection,slice) and selection.step in (None,1):
            start, stop, _ = selection.indices(len(self))
            if stop > start:
                pixels, indices = _source_slice(self.demo,self.key,start+self.offset,stop+self.offset)
                return pixels[indices]
        return self.dataset[selection]


class SourceFrameWindowMixin:
    """Use before the official SequenceDataset in the training dataset's base classes."""
    def get_dataset_for_ep(self, ep, key):
        import h5py
        dataset = super().get_dataset_for_ep(ep,key)
        side, _, camera = key.partition('/')
        if side in ('obs','next_obs') and isinstance(dataset,h5py.Dataset) and dataset.is_virtual:
            demo = self.hdf5_file['data'][ep]
            if 'frame_sources' in demo and camera in demo['frame_sources']:
                return _ImageSlice(dataset,demo,camera,int(side=='next_obs'))
        return dataset
