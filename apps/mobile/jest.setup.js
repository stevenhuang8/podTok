/* global jest */
jest.mock('@react-native-async-storage/async-storage', () =>
  require('@react-native-async-storage/async-storage/jest'),
);
jest.mock('react-native-safe-area-context', () =>
  require('react-native-safe-area-context/jest/mock').default,
);
// Native module; tests set pick()'s result with jest.mocked(pick).
jest.mock('@react-native-documents/picker', () => ({
  pick: jest.fn(),
  types: { allFiles: '*/*' },
  errorCodes: { OPERATION_CANCELED: 'OPERATION_CANCELED' },
  isErrorWithCode: e => typeof e === 'object' && e !== null && 'code' in e,
}));
// Use React Native's FormData (file parts as {uri, name, type}), not Node's. RN doesn't
// export it from the package root, so this deep import is the only way to get it.
// eslint-disable-next-line @react-native/no-deep-imports
global.FormData = require('react-native/Libraries/Network/FormData').default;
