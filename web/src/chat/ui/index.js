// Discovers every Agent-specific chat UI folder (see registry.js).
const modules = import.meta.glob('./*/index.js', { eager: true });

export const ADAPTERS = Object.values(modules).map(module => module.default).filter(Boolean);
export { adapterFor, adapterPrepare, adapterRequest, adapterUploads } from './registry.js';
