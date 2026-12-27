from django.db import migrations


class Migration(migrations.Migration):
    """The plan's own reference number. The values stay the same."""

    dependencies = [('payment', '0007_alter_employersubscription_employer_and_more')]

    operations = [
        migrations.RenameField('employersubscription', 'razorpay_subscription_id', 'reference'),
    ]
