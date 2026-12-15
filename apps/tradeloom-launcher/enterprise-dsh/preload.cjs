const { contextBridge, ipcRenderer } = require('electron')

contextBridge.exposeInMainWorld('enterpriseWorkbench', {
  activateLocalScene: id => ipcRenderer.send('enterprise-dsh:active-local-scene', id),
  localFiles: (id, request) => ipcRenderer.invoke('enterprise-dsh:local-files', id, request),
  onWorkflowFolderChanged: handler => {
    const receive = (_event, id) => handler(id)
    ipcRenderer.on('enterprise-dsh:workflow-folder-changed', receive)
    return () => ipcRenderer.removeListener('enterprise-dsh:workflow-folder-changed', receive)
  },
  onDeliveryPreview: handler => {
    const receive = (_event, id) => handler(id)
    ipcRenderer.on('enterprise-dsh:delivery-preview', receive)
    return () => ipcRenderer.removeListener('enterprise-dsh:delivery-preview', receive)
  },
  scenes: () => ipcRenderer.invoke('enterprise-dsh:scenes'),
  legacyLayoutImportEligible: () => ipcRenderer.invoke('enterprise-dsh:legacy-layout-import-eligible'),
  legacyLayoutAvailable: () => ipcRenderer.invoke('enterprise-dsh:legacy-layout-available'),
  readLegacyLayout: () => ipcRenderer.invoke('enterprise-dsh:read-legacy-layout'),
  readLegacyLayoutFromLauncher: () => ipcRenderer.invoke('enterprise-dsh:read-legacy-layout-from-launcher'),
  openMemory: () => ipcRenderer.invoke('enterprise-dsh:workbench-memory'),
  openErpNextStatus: () => ipcRenderer.invoke('enterprise-dsh:open-erpnext-status'),
  databaseBackup: action => ipcRenderer.invoke('enterprise-dsh:database-backup', action),
  openServerConnection: () => ipcRenderer.invoke('enterprise-dsh:server-connection'),
  openPersonalConnection: () => ipcRenderer.invoke('enterprise-dsh:personal-connection'),
  localOwnerProvider: (operation, value) => ipcRenderer.invoke('enterprise-dsh:local-owner-provider', operation, value),
  switchLocalOwnerEdition: mode => ipcRenderer.invoke('enterprise-dsh:local-owner-switch', mode),
  detachScene: id => ipcRenderer.invoke('enterprise-dsh:detach', id),
  workflowPlacement: action => ipcRenderer.invoke('enterprise-dsh:workflow-placement', action),
  refreshWorkflowPanel: () => ipcRenderer.invoke('enterprise-dsh:workflow-refresh'),
  assistantPlacement: (id, action) => ipcRenderer.invoke('enterprise-dsh:assistant-placement', id, action),
  closeAssistantTab: id => ipcRenderer.send('enterprise-dsh:close-assistant-tab', id),
  onAssistantPlacement: handler => {
    const receive = (_event, id, value) => handler(id, value)
    ipcRenderer.on('enterprise-dsh:assistant-placement', receive)
    return () => ipcRenderer.removeListener('enterprise-dsh:assistant-placement', receive)
  },
  onWorkflowPlacement: handler => {
    const receive = (_event, detached) => handler(detached === true)
    ipcRenderer.on('enterprise-dsh:workflow-placement', receive)
    return () => ipcRenderer.removeListener('enterprise-dsh:workflow-placement', receive)
  },
  openProvider: id => ipcRenderer.invoke('enterprise-dsh:open-provider', id),
  placeAccountTitle: height => ipcRenderer.send('enterprise-dsh:account-title-height', height),
  toggleAccount: () => ipcRenderer.invoke('enterprise-dsh:account'),
  openAccountSettings: () => ipcRenderer.invoke('enterprise-dsh:account-settings'),
  openPluginManager: () => ipcRenderer.invoke('enterprise-dsh:account-plugins'),
  openApplicationMenu: (name, x, y, sourceEditor) => ipcRenderer.invoke('enterprise-dsh:application-menu', name, x, y, sourceEditor),
  resetNativeEditTarget: () => ipcRenderer.send('enterprise-dsh:reset-native-edit-target'),
  onNativeEditFocus: handler => {
    const receive = () => handler()
    ipcRenderer.on('enterprise-dsh:native-edit-focus', receive)
    return () => ipcRenderer.removeListener('enterprise-dsh:native-edit-focus', receive)
  },
  getAccountTheme: () => ipcRenderer.invoke('enterprise-dsh:get-account-theme'),
  setAccountTheme: preference => ipcRenderer.invoke('enterprise-dsh:set-account-theme', preference),
  onAccountTheme: handler => {
    const receive = (_event, theme) => handler(theme)
    ipcRenderer.on('enterprise-dsh:account-theme-state', receive)
    return () => ipcRenderer.removeListener('enterprise-dsh:account-theme-state', receive)
  },
  onAccountState: handler => {
    const receive = (_event, visible) => handler(visible === true)
    ipcRenderer.on('enterprise-dsh:account-state', receive)
    return () => ipcRenderer.removeListener('enterprise-dsh:account-state', receive)
  },
  windowAction: action => ipcRenderer.invoke('enterprise-dsh:window', action),
  setPanelTheme: theme => ipcRenderer.send('enterprise-dsh:theme', theme),
  dragPreview: (point, header, body, local) => ipcRenderer.send('enterprise-dsh:drag-preview', point, header, body, local),
  placePanel: (id, rect, generation, tabbed) => ipcRenderer.send('enterprise-dsh:place', [id, rect, generation, tabbed]),
  onAccessTab: handler => {
    const receive = (_event, id, version) => handler(id, version)
    ipcRenderer.on('enterprise-dsh:access-tab', receive)
    return () => ipcRenderer.removeListener('enterprise-dsh:access-tab', receive)
  },
  removePanel: (id, reason, generation) => ipcRenderer.send('enterprise-dsh:remove', id, reason, generation),
  onPanelReady: handler => {
    const receive = (_event, id, generation) => handler(id, generation)
    ipcRenderer.on('enterprise-dsh:panel-ready', receive)
    return () => ipcRenderer.removeListener('enterprise-dsh:panel-ready', receive)
  },
  onPanelUnavailable: handler => {
    const receive = (_event, id, generation) => handler(id, generation)
    ipcRenderer.on('enterprise-dsh:panel-unavailable', receive)
    return () => ipcRenderer.removeListener('enterprise-dsh:panel-unavailable', receive)
  },
})
