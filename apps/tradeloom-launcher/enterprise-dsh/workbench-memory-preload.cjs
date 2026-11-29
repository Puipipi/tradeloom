const { contextBridge, ipcRenderer } = require('electron')

contextBridge.exposeInMainWorld('workbenchMemory', {
  read: () => ipcRenderer.invoke('workbench-memory:read'),
  update: (revision, command) => ipcRenderer.invoke('workbench-memory:update', revision, command),
})
