'use strict'

const { contextBridge, ipcRenderer } = require('electron')

contextBridge.exposeInMainWorld('tradeLoomServer', {
  invoke: (action, input) => ipcRenderer.invoke('tl-server:invoke', action, input),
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
