// Omit empty file parts on orders with hundreds of styles.
document.querySelector("#instruction-print")?.addEventListener("formdata", event => {
    for (const field of event.target.querySelectorAll('input[type="file"]')) {
        if (!field.files.length) event.formData.delete(field.name);
    }
});
