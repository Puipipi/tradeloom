'use strict'

const { contextBridge, ipcRenderer } = require('electron')

contextBridge.exposeInMainWorld('tradeLoomServer', {
  invoke: (action, input) => ipcRenderer.invoke('tl-server:invoke', action, input),
  onStartupProgress: callback => {
    if (typeof callback !== 'function') return () => {}
    const stages = new Set(['runtime-files', 'runtime-packages', 'runtime-database',
      'postgresql', 'application', 'business-data', 'pages-access', 'web-service'])
    const listener = (_event, value) => {
      if (value && stages.has(value.stage)) callback(value.stage)
    }
    ipcRenderer.on('tl-server:startup-progress', listener)
    return () => ipcRenderer.removeListener('tl-server:startup-progress', listener)
  },
  onStartupHint: callback => {
    ipcRenderer.once('tl-server:startup-hint', (_event, hint) => {
      callback({
        autoStartFresh: hint?.autoStartFresh === true,
        initialSetupState: hint?.initialSetupState ?? null,
        localOwner: hint?.localOwner === true,
      })
    })
  },
})
