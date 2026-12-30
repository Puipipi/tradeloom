// Only the page loads assets. No filenames, remote endpoints, storage or network retries.
let engine, api;
self.onmessage = async ({data}) => {
  try {
    if (data.core && !engine) {
      const url = URL.createObjectURL(new Blob([data.core], {type:'text/javascript'}));
      try { importScripts(url); } finally { URL.revokeObjectURL(url); }
      engine = await TesseractCore({print:()=>{}, printErr:()=>{}});
      engine.FS.writeFile('chi_sim.traineddata', new Uint8Array(data.model));
      engine.FS.writeFile('/config', '');
      api = new engine.TessBaseAPI();
      if (api.Init(null, 'chi_sim', 1, '/config') !== 0) throw Error();
      api.SetVariable('tessedit_pageseg_mode', '6');
      self.postMessage({ready:true});
    } else if (api && data.image) {
      engine.FS.writeFile('/input', new Uint8Array(data.image));
      if (api.SetImageFile(1, 0) === 1 || api.Recognize(null) !== 0) throw Error();
      const raw = api.GetUTF8Text().trim();
      self.postMessage({text:raw.slice(0, 4000), clipped:raw.length > 4000});
      self.close();
    } else throw Error();
  } catch (e) {
    self.postMessage({failed:true});
    self.close();
  }
};
