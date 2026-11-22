import click


@click.command()
@click.version_option(package_name='calibre-webui')
def main():
    from calibre_webui import app

    app.run(debug=False)
