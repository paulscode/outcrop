import { VersionGraph } from '@start9labs/start-sdk'
import { v_0_1_0_0 } from './v0.1.0.0'
import { v_0_1_0_1 } from './v0.1.0.1'
import { v_0_1_0_2 } from './v0.1.0.2'
import { v_0_1_0_3 } from './v0.1.0.3'
import { v_0_1_0_4 } from './v0.1.0.4'
import { v_0_2_0_0 } from './v0.2.0.0'
import { v_0_2_1_0 } from './v0.2.1.0'
import { v_0_2_2_0 } from './v0.2.2.0'
import { v_0_3_0_0 } from './v0.3.0.0'
import { v_0_3_0_1 } from './v0.3.0.1'

export const versionGraph = VersionGraph.of({
  current: v_0_3_0_1,
  other: [
    v_0_3_0_0,
    v_0_2_2_0,
    v_0_2_1_0,
    v_0_2_0_0,
    v_0_1_0_4,
    v_0_1_0_3,
    v_0_1_0_2,
    v_0_1_0_1,
    v_0_1_0_0,
  ],
})
