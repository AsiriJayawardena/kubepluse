import { createContext } from 'react';

/** On the map the arrow keys reach the parts, and it is one tab stop (MapCanvas.tsx); in a list each part is one. */
export const PartTabIndex = createContext<0 | -1>(-1);

/** Whether core has a list of the pods. Without one a part never says that it has none (mapModel.ts, `podsRead`). */
export const PodsRead = createContext(true);
