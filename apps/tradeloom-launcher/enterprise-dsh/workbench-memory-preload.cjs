const { contextBridge, ipcRenderer } = require('electron')

contextBridge.exposeInMainWorld('workbenchMemory', {
  // Invalidate a pending approval without passing a draft, key or account.
  invalidateLeave: () => ipcRenderer.send('workbench-memory:invalidate-leave'),
  read: () => ipcRenderer.invoke('workbench-memory:read'),
  update: (revision, command) => ipcRenderer.invoke('workbench-memory:update', revision, command),
})
