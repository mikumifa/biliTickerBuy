import gradio as gr


def test_generated_file_can_be_downloaded(tmp_path):
    path = tmp_path / "配置.json"
    path.write_text("{}", encoding="utf8")
    with gr.Blocks():
        button = gr.DownloadButton("下载购票 JSON", visible=False)
        update = gr.update(value=str(path), visible=True)
        assert button.postprocess(update["value"]).path == str(path)
        assert update["visible"] and not button.visible
