"""The source workspace now opens with the report; opening is a no-op when it is open."""


def open_manager(app):
    for item in app.button:
        if item.label == "Manage source files":
            item.click().run()
            return app
    assert any(item.label == "Done with source files" for item in app.button)
    return app
