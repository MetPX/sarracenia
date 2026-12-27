import pytest
from unittest.mock import patch, MagicMock

import logging

import sarracenia
import sarracenia.config
from sarracenia.transfer.sftp import Sftp

logger = logging.getLogger(__name__)


@pytest.fixture
def sftp_options():
    options = sarracenia.config.default_config()
    options.sendTo = 'sftp://testuser@testhost/path'
    options.timeout = 5
    options.credentials = MagicMock()
    url = MagicMock()
    url.hostname = 'testhost'
    url.port = 22
    url.username = 'testuser'
    url.password = 'testpass'
    details = MagicMock()
    details.url = url
    details.ssh_keyfile = None
    options.credentials.get.return_value = (True, details)
    return options


class Test_SftpConnectCleanup:
    """Test that failed SFTP connections close sockets to prevent fd leaks."""

    @patch('sarracenia.transfer.sftp.paramiko.SSHClient')
    def test_connect_failure_closes_ssh(self, mock_ssh_class, sftp_options):
        """When ssh.connect() raises, the SSHClient should be closed."""
        mock_ssh = MagicMock()
        mock_ssh.connect.side_effect = Exception("Connection refused")
        mock_ssh_class.return_value = mock_ssh

        sftp = Sftp('sftp', sftp_options)
        result = sftp.connect()

        assert result is False
        mock_ssh.close.assert_called_once()
        assert sftp.ssh is None

    @patch('sarracenia.transfer.sftp.paramiko.SSHClient')
    def test_connect_auth_failure_closes_ssh(self, mock_ssh_class, sftp_options):
        """When ssh.connect() raises auth error, the SSHClient should be closed."""
        mock_ssh = MagicMock()
        mock_ssh.connect.side_effect = Exception("Authentication failed")
        mock_ssh_class.return_value = mock_ssh

        sftp = Sftp('sftp', sftp_options)
        result = sftp.connect()

        assert result is False
        mock_ssh.close.assert_called_once()

    @patch('sarracenia.transfer.sftp.paramiko.SSHClient')
    def test_connect_success_does_not_close(self, mock_ssh_class, sftp_options):
        """Successful connect should not close the connection."""
        mock_ssh = MagicMock()
        mock_sftp_channel = MagicMock()
        mock_sftp_channel.getcwd.return_value = '/home/testuser'
        mock_ssh.open_sftp.return_value = mock_sftp_channel
        mock_ssh_class.return_value = mock_ssh

        sftp = Sftp('sftp', sftp_options)
        result = sftp.connect()

        assert result is True
        mock_ssh.close.assert_not_called()
        assert sftp.connected is True

    @patch('sarracenia.transfer.sftp.paramiko.SSHClient')
    def test_repeated_connect_failures_no_fd_leak(self, mock_ssh_class, sftp_options):
        """Multiple failed connect attempts should each close their ssh client."""
        mock_ssh_instances = [MagicMock() for _ in range(5)]
        for m in mock_ssh_instances:
            m.connect.side_effect = Exception("Connection refused")

        sftp = Sftp('sftp', sftp_options)

        for i in range(5):
            mock_ssh_class.side_effect = [mock_ssh_instances[i]]
            result = sftp.connect()
            assert result is False

        for m in mock_ssh_instances:
            m.close.assert_called_once()


@pytest.mark.parametrize("timeout", [5, 45])
@pytest.mark.parametrize("use_password", [True, False])
@patch('sarracenia.transfer.sftp.paramiko.SSHClient')
def test_connect_uses_configured_banner_timeout(mock_ssh_class, use_password,
                                               timeout, sftp_options):
    sftp_options.timeout = timeout
    _, details = sftp_options.credentials.get.return_value
    if not use_password:
        details.url.password = None
        details.ssh_keyfile = 'test-key'

    sftp = Sftp('sftp', sftp_options)
    assert sftp.connect() is True

    mock_ssh = mock_ssh_class.return_value
    assert mock_ssh.connect.call_args.kwargs['timeout'] == timeout
    assert mock_ssh.connect.call_args.kwargs['banner_timeout'] == timeout
    if use_password:
        assert mock_ssh.connect.call_args.kwargs['allow_agent'] is False
        assert mock_ssh.connect.call_args.kwargs['look_for_keys'] is False
    else:
        assert mock_ssh.connect.call_args.kwargs['key_filename'] == 'test-key'
    mock_ssh.open_sftp.return_value.get_channel.return_value.settimeout.assert_called_once_with(timeout)
